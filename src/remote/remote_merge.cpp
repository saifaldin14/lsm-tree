#include "lsm_lab/remote_merge.hpp"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <stdexcept>
#include <type_traits>
#include <unordered_map>
#include <unistd.h>
#include <vector>

namespace lsm_lab
{
    static_assert(std::is_trivially_copyable_v<rocksdb::CompactionBuiltBlock>);
    static_assert(std::is_trivially_copyable_v<rocksdb::CompactionMergedEntry>);
    static_assert(std::is_trivially_copyable_v<ReplyHeader>);
    static_assert(std::is_trivially_copyable_v<RequestHeader>);

    namespace
    {
        constexpr std::uint32_t kMetaVersion = 4; // 2: TTL filter fields; 3: scheduling hints; 4: cut boundaries
        constexpr std::size_t kAlign = 64;

        std::size_t align_up(std::size_t value) { return (value + kAlign - 1) / kAlign * kAlign; }

        class Writer
        {
        public:
            template <typename T>
            void put(T value)
            {
                static_assert(std::is_trivially_copyable_v<T>);
                out_.append(reinterpret_cast<const char *>(&value), sizeof(T));
            }
            void put_string(const std::string &value)
            {
                put<std::uint64_t>(value.size());
                out_.append(value);
            }
            std::string take() { return std::move(out_); }

        private:
            std::string out_;
        };

        class Reader
        {
        public:
            Reader(const char *data, std::size_t bytes) : p_(data), end_(data + bytes) {}
            template <typename T>
            T get()
            {
                if (static_cast<std::size_t>(end_ - p_) < sizeof(T))
                    throw std::runtime_error("truncated merge request metadata");
                T value;
                std::memcpy(&value, p_, sizeof(T));
                p_ += sizeof(T);
                return value;
            }
            std::string get_string()
            {
                const auto size = get<std::uint64_t>();
                if (static_cast<std::uint64_t>(end_ - p_) < size)
                    throw std::runtime_error("truncated merge request metadata");
                std::string value(p_, size);
                p_ += size;
                return value;
            }

        private:
            const char *p_;
            const char *end_;
        };

        thread_local const PreloadedMergeBlocks *t_preloaded = nullptr;

        std::uint64_t elapsed_ns(std::chrono::steady_clock::time_point since)
        {
            return static_cast<std::uint64_t>(
                std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now() - since)
                    .count());
        }

        rocksdb::Status make_status(std::uint32_t code, const std::string &message)
        {
            using Code = rocksdb::Status::Code;
            switch (static_cast<Code>(code))
            {
            case Code::kOk:
                return rocksdb::Status::OK();
            case Code::kNotSupported:
                return rocksdb::Status::NotSupported("remote: " + message);
            case Code::kCorruption:
                return rocksdb::Status::Corruption("remote: " + message);
            case Code::kInvalidArgument:
                return rocksdb::Status::InvalidArgument("remote: " + message);
            case Code::kIOError:
                return rocksdb::Status::IOError("remote: " + message);
            case Code::kBusy:
                return rocksdb::Status::Busy("remote: " + message);
            default:
                return rocksdb::Status::Aborted("remote: " + message);
            }
        }

        // Built output or entry stream that lives in a reply buffer.
        class RemoteMergedInput final : public rocksdb::CompactionMergedInput
        {
        public:
            RemoteMergedInput(std::shared_ptr<const char> reply, const ReplyHeader &header)
                : reply_(std::move(reply)), dropped_(header.dropped)
            {
                const char *payload = reply_.get() + header.payload_offset;
                if (header.kind == 1)
                {
                    std::size_t offset = 0;
                    built_.blocks = reinterpret_cast<const rocksdb::CompactionBuiltBlock *>(payload);
                    built_.block_count = header.block_count;
                    offset = align_up(header.block_count * sizeof(rocksdb::CompactionBuiltBlock));
                    built_.contents = payload + offset;
                    built_.contents_capacity = header.contents_bytes;
                    offset = align_up(offset + header.contents_bytes);
                    built_.keys = payload + offset;
                    offset = align_up(offset + header.keys_bytes);
                    built_.hashes = reinterpret_cast<const std::uint64_t *>(payload + offset);
                    built_.entries = header.entries;
                    built_valid_ = true;
                }
                else
                {
                    packed_ = payload;
                    entries_ = reinterpret_cast<const rocksdb::CompactionMergedEntry *>(
                        payload + align_up(header.packed_bytes));
                    count_ = header.entries;
                }
            }
            std::size_t size() const noexcept override { return count_; }
            rocksdb::Slice key(std::size_t index) const noexcept override
            {
                return {packed_ + entries_[index].offset, entries_[index].key_bytes};
            }
            rocksdb::Slice value(std::size_t index) const noexcept override
            {
                return {packed_ + entries_[index].offset + entries_[index].key_bytes, entries_[index].value_bytes};
            }
            const char *packed_data() const noexcept override { return built_valid_ ? nullptr : packed_; }
            const rocksdb::CompactionMergedEntry *packed_entries() const noexcept override
            {
                return built_valid_ ? nullptr : entries_;
            }
            rocksdb::CompactionMergeDropped dropped() const noexcept override { return dropped_; }
            const rocksdb::CompactionBuiltOutput *built_output() const noexcept override
            {
                return built_valid_ ? &built_ : nullptr;
            }

        private:
            std::shared_ptr<const char> reply_;
            rocksdb::CompactionMergeDropped dropped_;
            rocksdb::CompactionBuiltOutput built_;
            bool built_valid_ = false;
            const char *packed_ = nullptr;
            const rocksdb::CompactionMergedEntry *entries_ = nullptr;
            std::size_t count_ = 0;
        };

        class RemoteTransform final : public BatchTransform
        {
        public:
            explicit RemoteTransform(Endpoint endpoint) : endpoint_(std::move(endpoint))
            {
                const char *configured = std::getenv("LSM_REMOTE_CONNECTIONS");
                const auto parsed = configured == nullptr ? 0 : std::strtoull(configured, nullptr, 10);
                limit_ = parsed == 0 ? 2 : static_cast<std::size_t>(parsed);
                const char *retries = std::getenv("LSM_REMOTE_RETRIES");
                retries_ = retries == nullptr ? 2 : std::max(0, std::atoi(retries));
                const char *per_connection = std::getenv("LSM_REMOTE_JOBS_PER_CONNECTION");
                per_connection_ = per_connection == nullptr ? 0 : std::strtoull(per_connection, nullptr, 10);
                // Connect once up front so a missing server fails fast.
                idle_.push_back(connect_rpc(endpoint_));
                created_ = 1;
                description_ = idle_.back()->describe();
            }

            std::string name() const override { return "remote_merge"; }
            std::string device() const override { return description_; }
            nlohmann::json extra_statistics() const override { return {{"merge_remote_retries", retried_.load()},
                                                                         {"merge_connections_recycled", recycled_.load()}}; }

        protected:
            rocksdb::Status execute(const std::string &input, const std::vector<BlockDescriptor> &blocks,
                                    std::vector<std::string> *output) override
            {
                return execute_cpu_batch(input, blocks, output);
            }

            rocksdb::Status execute_merge(const rocksdb::CompactionMergeRequest &request,
                                          std::unique_ptr<rocksdb::CompactionMergedInput> *output,
                                          MergeRunStats *stats) override
            {
                // A merge request carries all of its input, so a call that failed on its connection,
                // or that a draining server refused, is retried on a new connection.
                rocksdb::Status status;
                for (int attempt = 0;; ++attempt)
                {
                    bool retry = false;
                    status = attempt_merge(request, output, stats, &retry);
                    if (!retry || attempt >= retries_)
                        return status;
                    retried_.fetch_add(1);
                }
            }

        private:
            rocksdb::Status attempt_merge(const rocksdb::CompactionMergeRequest &request,
                                          std::unique_ptr<rocksdb::CompactionMergedInput> *output,
                                          MergeRunStats *stats, bool *retry)
            {
                auto client = acquire();
                bool healthy = false;
                struct Release
                {
                    RemoteTransform *self;
                    std::unique_ptr<RpcClient> *client;
                    bool *healthy;
                    ~Release() { self->release(std::move(*client), *healthy); }
                } release{this, &client, &healthy};

                const auto read_started = std::chrono::steady_clock::now();
                const auto meta = encode_merge_request(request);
                const auto blocks_bytes = merge_serialized_bytes(request);
                RequestHeader header;
                header.kind = RpcKind::merge;
                header.meta_bytes = meta.size();
                header.blocks_offset = align_up(sizeof(RequestHeader) + meta.size());
                header.blocks_bytes = blocks_bytes;
                const auto total = header.blocks_offset + blocks_bytes;
                char *buffer = client->request_buffer(total);
                std::memcpy(buffer, &header, sizeof(header));
                std::memcpy(buffer + sizeof(header), meta.data(), meta.size());
                std::vector<std::uint64_t> offsets;
                auto status = read_merge_blocks(request, buffer + header.blocks_offset, &offsets);
                if (!status.ok())
                {
                    healthy = true;
                    return status;
                }
                const auto read_ns = elapsed_ns(read_started);
                record_request(buffer, total);

                const auto call_started = std::chrono::steady_clock::now();
                std::shared_ptr<const char> reply;
                std::size_t reply_bytes = 0;
                status = client->call(total, &reply, &reply_bytes);
                if (!status.ok())
                {
                    *retry = true;
                    return status;
                }
                const auto remote_ns = elapsed_ns(call_started);
                ReplyHeader answer;
                if (reply_bytes < sizeof(answer))
                    return rocksdb::Status::Corruption("short remote merge reply");
                std::memcpy(&answer, reply.get(), sizeof(answer));
                if (answer.magic != ReplyHeader{}.magic)
                    return rocksdb::Status::Corruption("bad remote merge reply");
                const std::string message(reply.get() + sizeof(answer), answer.message_bytes);
                if (answer.status == static_cast<std::uint32_t>(rocksdb::Status::Code::kBusy))
                {
                    // The server is draining: drop this connection so the retry connects afresh.
                    *retry = true;
                    return make_status(answer.status, message);
                }
                healthy = true;
                if (answer.status != 0)
                    return make_status(answer.status, message);
                if (stats != nullptr)
                {
                    *stats = answer.stats;
                    stats->upstream_remote_ns = answer.stats.remote_ns;
                    stats->upstream_server_ns = answer.stats.server_ns;
                    stats->read_ns = read_ns;
                    stats->remote_ns = remote_ns;
                    stats->server_ns = answer.server_ns;
                    stats->sent_bytes = total;
                    stats->received_bytes = reply_bytes;
                }
                *output = std::make_unique<RemoteMergedInput>(std::move(reply), answer);
                return rocksdb::Status::OK();
            }

            // LSM_REMOTE_RECORD_DIR: the first LSM_REMOTE_RECORD_LIMIT (default 64) requests are
            // written there as complete frames, for replay by lsm_rpc_bench --replay.
            static void record_request(const char *frame, std::size_t bytes)
            {
                static const char *directory = std::getenv("LSM_REMOTE_RECORD_DIR");
                if (directory == nullptr)
                    return;
                static const unsigned long limit = [] {
                    const char *configured = std::getenv("LSM_REMOTE_RECORD_LIMIT");
                    return configured == nullptr ? 64UL : std::strtoul(configured, nullptr, 10);
                }();
                static std::atomic<unsigned long> count{0};
                const auto number = count.fetch_add(1);
                if (number >= limit)
                    return;
                const auto path = std::string(directory) + "/" + std::to_string(::getpid()) + "-" +
                                  std::to_string(number) + ".req";
                if (std::FILE *file = std::fopen(path.c_str(), "wb"))
                {
                    std::fwrite(frame, 1, bytes, file);
                    std::fclose(file);
                }
            }

            std::unique_ptr<RpcClient> acquire()
            {
                std::unique_lock lock(mutex_);
                ready_.wait(lock, [&] { return !idle_.empty() || created_ < limit_; });
                if (!idle_.empty())
                {
                    auto client = std::move(idle_.back());
                    idle_.pop_back();
                    return client;
                }
                ++created_;
                lock.unlock();
                try
                {
                    return connect_rpc(endpoint_);
                }
                catch (...)
                {
                    const std::lock_guard guard(mutex_);
                    --created_;
                    ready_.notify_one();
                    throw;
                }
            }

            void release(std::unique_ptr<RpcClient> client, bool healthy)
            {
                const std::lock_guard guard(mutex_);
                // A connection that failed mid-call, or whose server is draining, is dropped with
                // every idle one (they lead to the same server); the next job reconnects.
                if (healthy && client)
                {
                    // LSM_REMOTE_JOBS_PER_CONNECTION: a connection is closed after that many jobs,
                    // so a load balancer in front of several servers (e.g. a Kubernetes Service)
                    // spreads later jobs over servers added since.
                    if (per_connection_ == 0 || ++uses_[client.get()] < per_connection_)
                    {
                        idle_.push_back(std::move(client));
                        ready_.notify_one();
                        return;
                    }
                    uses_.erase(client.get());
                    recycled_.fetch_add(1);
                    --created_;
                    ready_.notify_one();
                    return;
                }
                uses_.erase(client.get());
                for (const auto &idle : idle_)
                    uses_.erase(idle.get());
                created_ -= 1 + idle_.size();
                idle_.clear();
                ready_.notify_all();
            }

            Endpoint endpoint_;
            std::string description_;
            std::size_t limit_ = 2;
            int retries_ = 2;
            std::uint64_t per_connection_ = 0;
            std::unordered_map<const RpcClient *, std::uint64_t> uses_;
            std::atomic<std::uint64_t> retried_{0};
            std::atomic<std::uint64_t> recycled_{0};
            std::mutex mutex_;
            std::condition_variable ready_;
            std::vector<std::unique_ptr<RpcClient>> idle_;
            std::size_t created_ = 0;
        };

        void copy_into(char *base, std::size_t &offset, const void *data, std::size_t bytes)
        {
            if (bytes != 0)
                std::memcpy(base + offset, data, bytes);
            offset = align_up(offset + bytes);
        }

        std::size_t write_reply(ReplySink &sink, ReplyHeader header, const std::string &message,
                                const rocksdb::CompactionMergedInput *output)
        {
            header.message_bytes = message.size();
            header.payload_offset = align_up(sizeof(ReplyHeader) + message.size());
            std::size_t payload = 0;
            const rocksdb::CompactionBuiltOutput *built = output ? output->built_output() : nullptr;
            const char *packed = nullptr;
            const rocksdb::CompactionMergedEntry *packed_entries = nullptr;
            std::vector<rocksdb::CompactionMergedEntry> entries;
            if (built != nullptr)
            {
                header.kind = 1;
                header.block_count = built->block_count;
                header.entries = built->entries;
                for (std::size_t index = 0; index < built->block_count; ++index)
                {
                    const auto &block = built->blocks[index];
                    // Includes each block's trailer gap when the producer left one.
                    header.contents_bytes = std::max<std::uint64_t>(
                        header.contents_bytes,
                        std::min<std::uint64_t>(block.contents_offset + block.contents_bytes + rocksdb::kBuiltTrailerGap,
                                                std::max(built->contents_capacity,
                                                         block.contents_offset + block.contents_bytes)));
                    header.keys_bytes = std::max<std::uint64_t>(
                        header.keys_bytes, block.keys_offset + block.first_key_bytes + block.last_key_bytes);
                    header.hash_count = std::max<std::uint64_t>(header.hash_count, block.hash_offset + block.hash_count);
                }
                payload = align_up(header.block_count * sizeof(rocksdb::CompactionBuiltBlock)) +
                          align_up(header.contents_bytes) + align_up(header.keys_bytes) +
                          align_up(header.hash_count * sizeof(std::uint64_t));
            }
            else if (output != nullptr)
            {
                header.kind = 2;
                header.entries = output->size();
                packed = output->packed_data();
                packed_entries = output->packed_entries();
                if (packed == nullptr || packed_entries == nullptr)
                {
                    // Pack the stream ourselves: key then value for each entry.
                    entries.resize(output->size());
                    std::uint64_t bytes = 0;
                    for (std::size_t index = 0; index < output->size(); ++index)
                    {
                        entries[index] = {bytes, static_cast<std::uint32_t>(output->key(index).size()),
                                          static_cast<std::uint32_t>(output->value(index).size())};
                        bytes += entries[index].key_bytes + entries[index].value_bytes;
                    }
                    header.packed_bytes = bytes;
                }
                else
                {
                    for (std::size_t index = 0; index < output->size(); ++index)
                        header.packed_bytes = std::max<std::uint64_t>(
                            header.packed_bytes, packed_entries[index].offset + packed_entries[index].key_bytes +
                                                     packed_entries[index].value_bytes);
                }
                payload = align_up(header.packed_bytes) + header.entries * sizeof(rocksdb::CompactionMergedEntry);
            }
            const auto total = header.payload_offset + payload;
            char *out = sink.reserve(total);
            std::memcpy(out, &header, sizeof(header));
            std::memcpy(out + sizeof(header), message.data(), message.size());
            std::size_t offset = header.payload_offset;
            if (header.kind == 1)
            {
                copy_into(out, offset, built->blocks, header.block_count * sizeof(rocksdb::CompactionBuiltBlock));
                copy_into(out, offset, built->contents, header.contents_bytes);
                copy_into(out, offset, built->keys, header.keys_bytes);
                copy_into(out, offset, built->hashes, header.hash_count * sizeof(std::uint64_t));
            }
            else if (header.kind == 2 && entries.empty())
            {
                copy_into(out, offset, packed, header.packed_bytes);
                copy_into(out, offset, packed_entries, header.entries * sizeof(rocksdb::CompactionMergedEntry));
            }
            else if (header.kind == 2)
            {
                char *base = out + offset;
                for (std::size_t index = 0; index < entries.size(); ++index)
                {
                    const auto key = output->key(index);
                    const auto value = output->value(index);
                    std::memcpy(base + entries[index].offset, key.data(), key.size());
                    std::memcpy(base + entries[index].offset + key.size(), value.data(), value.size());
                }
                offset = align_up(offset + header.packed_bytes);
                copy_into(out, offset, entries.data(), entries.size() * sizeof(rocksdb::CompactionMergedEntry));
            }
            return total;
        }
    }

    Endpoint parse_endpoint(const std::string &text)
    {
        if (text.rfind("unix://", 0) == 0)
        {
            Endpoint endpoint;
            endpoint.scheme = "unix";
            endpoint.host = text.substr(7);
            if (endpoint.host.empty())
                throw std::invalid_argument("endpoint must be unix://<socket path>: " + text);
            return endpoint;
        }
        const auto scheme_end = text.find("://");
        const auto port_start = text.rfind(':');
        if (scheme_end == std::string::npos || port_start == std::string::npos || port_start <= scheme_end + 3)
            throw std::invalid_argument("endpoint must be tcp://host:port or rdma://host:port: " + text);
        Endpoint endpoint;
        endpoint.scheme = text.substr(0, scheme_end);
        endpoint.host = text.substr(scheme_end + 3, port_start - scheme_end - 3);
        const auto port = std::stoul(text.substr(port_start + 1));
        if (port > 65535 || (endpoint.scheme != "tcp" && endpoint.scheme != "rdma"))
            throw std::invalid_argument("endpoint must be tcp://host:port or rdma://host:port: " + text);
        endpoint.port = static_cast<std::uint16_t>(port);
        return endpoint;
    }

    std::string encode_merge_request(const rocksdb::CompactionMergeRequest &request)
    {
        Writer w;
        w.put<std::uint32_t>(kMetaVersion);
        w.put<std::uint64_t>(request.files.size());
        for (const auto &file : request.files)
        {
            w.put<std::uint64_t>(file.file_number);
            w.put<std::uint64_t>(file.file_size);
            w.put<std::int32_t>(file.level);
            w.put<std::uint64_t>(file.blocks.size());
            for (const auto &block : file.blocks)
            {
                w.put<std::uint64_t>(block.offset);
                w.put<std::uint32_t>(block.size);
                w.put<std::uint32_t>(block.checksum_modifier);
            }
        }
        w.put<std::uint8_t>(request.has_start);
        w.put<std::uint8_t>(request.has_end);
        w.put_string(request.start_user_key);
        w.put_string(request.end_user_key);
        w.put<std::uint8_t>(request.drop_hidden);
        w.put<std::uint64_t>(request.snapshots.size());
        for (const auto snapshot : request.snapshots)
            w.put<std::uint64_t>(snapshot);
        const auto &o = request.output;
        w.put<std::uint8_t>(o.enabled);
        w.put<std::uint32_t>(o.block_bytes);
        w.put<std::uint32_t>(o.block_size_deviation);
        w.put<std::uint32_t>(o.restart_interval);
        w.put<std::uint32_t>(o.max_compressed_bytes_per_kb);
        w.put<std::uint8_t>(o.lz4);
        w.put<std::uint8_t>(o.zstd);
        w.put<std::uint8_t>(o.zero_sequences);
        w.put<std::uint64_t>(o.earliest_snapshot);
        w.put<std::uint8_t>(o.filter_hashes);
        w.put<std::uint8_t>(o.bottommost);
        w.put<std::uint64_t>(o.earliest_snapshot_seq);
        w.put<std::uint8_t>(o.check_beyond_ranges);
        w.put<std::uint64_t>(o.beyond_ranges.size());
        for (const auto &[smallest, largest] : o.beyond_ranges)
        {
            w.put_string(smallest);
            w.put_string(largest);
        }
        for (const auto *keys : {&o.cut_smallest, &o.cut_largest})
        {
            w.put<std::uint64_t>(keys->size());
            for (const auto &key : *keys)
                w.put_string(key);
        }
        w.put<std::uint8_t>(o.ttl);
        w.put<std::uint32_t>(o.ttl_offset);
        w.put<std::uint64_t>(o.ttl_duration);
        w.put<std::uint64_t>(o.ttl_now);
        w.put_string(request.tenant);
        w.put<std::int32_t>(request.output_level);
        w.put<std::int32_t>(request.level0_files);
        w.put<std::int32_t>(request.level0_slowdown_trigger);
        w.put<std::uint8_t>(request.write_stalled);
        return w.take();
    }

    rocksdb::Status decode_merge_request(const char *data, std::size_t bytes, rocksdb::CompactionMergeRequest *request)
    {
        try
        {
            Reader r(data, bytes);
            if (r.get<std::uint32_t>() != kMetaVersion)
                return rocksdb::Status::NotSupported("merge request metadata version");
            request->files.resize(r.get<std::uint64_t>());
            for (auto &file : request->files)
            {
                file.file_number = r.get<std::uint64_t>();
                file.file_size = r.get<std::uint64_t>();
                file.level = r.get<std::int32_t>();
                file.blocks.resize(r.get<std::uint64_t>());
                for (auto &block : file.blocks)
                {
                    block.offset = r.get<std::uint64_t>();
                    block.size = r.get<std::uint32_t>();
                    block.checksum_modifier = r.get<std::uint32_t>();
                }
            }
            request->has_start = r.get<std::uint8_t>() != 0;
            request->has_end = r.get<std::uint8_t>() != 0;
            request->start_user_key = r.get_string();
            request->end_user_key = r.get_string();
            request->drop_hidden = r.get<std::uint8_t>() != 0;
            request->snapshots.resize(r.get<std::uint64_t>());
            for (auto &snapshot : request->snapshots)
                snapshot = r.get<std::uint64_t>();
            auto &o = request->output;
            o.enabled = r.get<std::uint8_t>() != 0;
            o.block_bytes = r.get<std::uint32_t>();
            o.block_size_deviation = r.get<std::uint32_t>();
            o.restart_interval = r.get<std::uint32_t>();
            o.max_compressed_bytes_per_kb = r.get<std::uint32_t>();
            o.lz4 = r.get<std::uint8_t>() != 0;
            o.zstd = r.get<std::uint8_t>() != 0;
            o.zero_sequences = r.get<std::uint8_t>() != 0;
            o.earliest_snapshot = r.get<std::uint64_t>();
            o.filter_hashes = r.get<std::uint8_t>() != 0;
            o.bottommost = r.get<std::uint8_t>() != 0;
            o.earliest_snapshot_seq = r.get<std::uint64_t>();
            o.check_beyond_ranges = r.get<std::uint8_t>() != 0;
            o.beyond_ranges.resize(r.get<std::uint64_t>());
            for (auto &[smallest, largest] : o.beyond_ranges)
            {
                smallest = r.get_string();
                largest = r.get_string();
            }
            for (auto *keys : {&o.cut_smallest, &o.cut_largest})
            {
                keys->resize(r.get<std::uint64_t>());
                for (auto &key : *keys)
                    key = r.get_string();
            }
            o.ttl = r.get<std::uint8_t>() != 0;
            o.ttl_offset = r.get<std::uint32_t>();
            o.ttl_duration = r.get<std::uint64_t>();
            o.ttl_now = r.get<std::uint64_t>();
            request->tenant = r.get_string();
            request->output_level = r.get<std::int32_t>();
            request->level0_files = r.get<std::int32_t>();
            request->level0_slowdown_trigger = r.get<std::int32_t>();
            request->write_stalled = r.get<std::uint8_t>() != 0;
            return rocksdb::Status::OK();
        }
        catch (const std::exception &error)
        {
            return rocksdb::Status::Corruption(error.what());
        }
    }

    namespace
    {
        std::atomic<void (*)(void *, std::size_t)> g_pin{nullptr};
        std::atomic<void (*)(void *)> g_unpin{nullptr};
    }

    void set_host_buffer_hooks(HostBufferHooks hooks)
    {
        g_pin = hooks.pin;
        g_unpin = hooks.unpin;
    }

    void pin_host_buffer(void *data, std::size_t bytes)
    {
        if (auto *pin = g_pin.load())
            pin(data, bytes);
    }

    void unpin_host_buffer(void *data)
    {
        if (auto *unpin = g_unpin.load())
            unpin(data);
    }

    PreloadedMergeBlocks::PreloadedMergeBlocks(const char *data, std::size_t bytes)
        : data_(data), bytes_(bytes), previous_(t_preloaded)
    {
        t_preloaded = this;
    }
    PreloadedMergeBlocks::~PreloadedMergeBlocks() { t_preloaded = previous_; }
    const PreloadedMergeBlocks *PreloadedMergeBlocks::current() { return t_preloaded; }

    std::shared_ptr<BatchTransform> make_remote_transform(const std::string &endpoint)
    {
        std::string text = endpoint;
        if (text.empty())
        {
            const char *configured = std::getenv("LSM_REMOTE_ENDPOINT");
            if (configured == nullptr)
                throw std::invalid_argument(
                    "remote_merge needs LSM_REMOTE_ENDPOINT (tcp://host:port or rdma://host:port)");
            text = configured;
        }
        auto transform = std::make_shared<RemoteTransform>(parse_endpoint(text));
        transform->enable_merged_input();
        return transform;
    }

    std::string fetch_remote_statistics(const std::string &endpoint)
    {
        auto client = connect_rpc(parse_endpoint(endpoint));
        RequestHeader header;
        header.kind = RpcKind::statistics;
        header.blocks_offset = align_up(sizeof(header));
        std::memcpy(client->request_buffer(header.blocks_offset), &header, sizeof(header));
        std::shared_ptr<const char> reply;
        std::size_t reply_bytes = 0;
        const auto status = client->call(header.blocks_offset, &reply, &reply_bytes);
        if (!status.ok())
            throw std::runtime_error("remote statistics: " + status.ToString());
        ReplyHeader answer;
        std::memcpy(&answer, reply.get(), sizeof(answer));
        return std::string(reply.get() + sizeof(answer), answer.message_bytes);
    }

    RpcHandler make_merge_handler(std::shared_ptr<BatchTransform> transform)
    {
        return [transform](const char *data, std::size_t bytes, ReplySink &sink) -> std::size_t {
            const auto started = std::chrono::steady_clock::now();
            ReplyHeader reply;
            RequestHeader header;
            const auto fail = [&](rocksdb::Status::Code code, const std::string &message) {
                reply.status = static_cast<std::uint32_t>(code);
                return write_reply(sink, reply, message, nullptr);
            };
            if (bytes < sizeof(header))
                return fail(rocksdb::Status::Code::kCorruption, "short request");
            std::memcpy(&header, data, sizeof(header));
            if (header.magic != RequestHeader{}.magic)
                return fail(rocksdb::Status::Code::kCorruption, "bad request magic");
            if (header.kind == RpcKind::statistics)
                return write_reply(sink, reply, transform->statistics().dump(), nullptr);
            if (header.kind == RpcKind::echo)
            {
                const auto total = std::max<std::size_t>(header.meta_bytes, sizeof(ReplyHeader));
                std::memcpy(sink.reserve(total), &reply, sizeof(reply));
                return total;
            }
            if (header.kind != RpcKind::merge || header.blocks_offset + header.blocks_bytes > bytes ||
                sizeof(header) + header.meta_bytes > header.blocks_offset)
                return fail(rocksdb::Status::Code::kCorruption, "malformed request");
            rocksdb::CompactionMergeRequest request;
            auto status = decode_merge_request(data + sizeof(header), header.meta_bytes, &request);
            std::unique_ptr<rocksdb::CompactionMergedInput> output;
            if (status.ok())
            {
                const PreloadedMergeBlocks preloaded(data + header.blocks_offset, header.blocks_bytes);
                status = transform->merge_with_stats(request, &output, &reply.stats);
            }
            if (!status.ok())
            {
                reply.subcode = static_cast<std::uint32_t>(status.subcode());
                return fail(status.code(), status.ToString());
            }
            reply.dropped = output->dropped();
            reply.server_ns = elapsed_ns(started);
            return write_reply(sink, reply, {}, output.get());
        };
    }

    RpcHandler Drain::wrap(RpcHandler handler)
    {
        return [this, handler = std::move(handler)](const char *data, std::size_t bytes, ReplySink &sink) {
            RequestHeader header;
            const bool merge = bytes >= sizeof(header) &&
                               (std::memcpy(&header, data, sizeof(header)), header.kind == RpcKind::merge);
            if (!merge)
                return handler(data, bytes, sink);
            // Counted before the check, so wait() never misses a merge that passed it.
            running_.fetch_add(1);
            const auto finish = [this] {
                if (running_.fetch_sub(1) == 1)
                {
                    const std::lock_guard guard(mutex_);
                    idle_.notify_all();
                }
            };
            if (draining_)
            {
                finish();
                refused_.fetch_add(1);
                ReplyHeader reply;
                reply.status = static_cast<std::uint32_t>(rocksdb::Status::Code::kBusy);
                return write_reply(sink, reply, "server draining", nullptr);
            }
            try
            {
                const auto answer = handler(data, bytes, sink);
                finish();
                return answer;
            }
            catch (...)
            {
                finish();
                throw;
            }
        };
    }

    void Drain::begin() { draining_ = true; }

    bool Drain::wait(std::chrono::milliseconds limit)
    {
        std::unique_lock lock(mutex_);
        return idle_.wait_for(lock, limit, [this] { return running_ == 0; });
    }
}
