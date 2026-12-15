// rocksdb_merge: the merged-input backend that runs RocksDB's own compaction code on one thread
// per request (results/PREREGISTRATION.md, E9). Same request and reply as cpu_merge/cuda_merge:
//
//   input   each listed data block is checksummed (ComputeBuiltinChecksum, as
//           VerifyBlockChecksum) and decompressed (DecompressSerializedBlock with the built-in
//           decompressor), then read through RocksDB's Block/DataBlockIter.
//   merge   one iterator per sorted run (each L0 file; all files of one deeper level) under
//           NewCompactionMergingIterator, clipped to the subcompaction bounds by
//           ClippingIterator, and CompactionIterator with the request's snapshots, earliest
//           snapshot, sequence-zeroing limit, bottommost flag, beyond-output-level key ranges
//           and the TTL filter.
//   output  BlockBuilder + FlushBlockBySizePolicy (plus the reply contract's cut every
//           kBuiltOutputChunkEntries entries and at every grandparent boundary), compressed by the built-in Compressor for the
//           column family's codec, CRC32C trailer checksums and GetSliceHash64 filter hashes.
//
// Adapters (the only code here that is not RocksDB's): RunIterator walks the blocks of one sorted
// run, RequestCompaction answers CompactionIterator's questions about the compaction from the
// request, and FixedTimeTtlFilter applies LsmTtlCompactionFilter at the request's fixed time.
// Requests whose output spec is disabled, or whose output has an entry the built-block contract
// excludes, get the merged entry stream instead: CompactionIterator with no compaction-specific
// rules, which drops exactly the hidden versions (drop_hidden).

#include "lsm_lab/merged_input.hpp"
#include "lsm_lab/remote_merge.hpp"

#include <rocksdb/lsm_ttl_compaction_filter.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <climits>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

#include "db/compaction/clipping_iterator.h"
#include "db/compaction/compaction_iterator.h"
#include "db/dbformat.h"
#include "db/merge_helper.h"
#include "db/range_del_aggregator.h"
#include "options/cf_options.h"
#include "rocksdb/advanced_compression.h"
#include "rocksdb/flush_block_policy.h"
#include "table/block_based/block.h"
#include "table/block_based/block_builder.h"
#include "table/compaction_merging_iterator.h"
#include "table/format.h"
#include "util/coding.h"
#include "util/hash.h"

namespace lsm_lab
{
    namespace
    {
        using rocksdb::Slice;
        using rocksdb::Status;

        constexpr std::uint32_t kTrailer = 5;
        constexpr std::size_t kMaxBuiltUserKeyBytes = 240;

        // A grandparent boundary between the previous and the current user key: some file's
        // smallest key in (previous, current] or largest key in [previous, current), as in the
        // reference and CUDA builders (CompactionOutputSpec::cut_smallest, cut_largest).
        bool grandparent_boundary(const rocksdb::CompactionOutputSpec &spec, const rocksdb::Slice &previous,
                                  const rocksdb::Slice &current)
        {
            const auto less = [](const auto &a, const auto &b) {
                return rocksdb::Slice(a).compare(rocksdb::Slice(b)) < 0;
            };
            const auto smallest = std::upper_bound(spec.cut_smallest.begin(), spec.cut_smallest.end(), previous, less);
            if (smallest != spec.cut_smallest.end() && rocksdb::Slice(*smallest).compare(current) <= 0)
                return true;
            const auto largest = std::lower_bound(spec.cut_largest.begin(), spec.cut_largest.end(), previous, less);
            return largest != spec.cut_largest.end() && rocksdb::Slice(*largest).compare(current) < 0;
        }

        const rocksdb::ImmutableOptions &immutable_options()
        {
            static const rocksdb::ImmutableOptions options{rocksdb::Options()};
            return options;
        }

        struct RunBlock
        {
            const char *data = nullptr; // contents followed by the 5-byte trailer
            std::uint32_t size = 0;
            std::uint32_t checksum_modifier = 0;
            std::size_t file = 0;
        };

        struct DecodeCounters
        {
            std::uint64_t blocks = 0;
            std::uint64_t decoded_bytes = 0;
        };

        // The blocks of one sorted run, in key order, read with RocksDB's block reader. Only
        // forward iteration (what compaction uses) is supported. Only Put and Delete entries are
        // accepted (NotSupported otherwise, as cpu_merge), and consecutive files of one run must
        // not overlap (NotSupported otherwise; the client then compacts locally).
        class RunIterator final : public rocksdb::InternalIterator
        {
        public:
            RunIterator(std::vector<RunBlock> blocks, const rocksdb::InternalKeyComparator *icmp,
                        rocksdb::Decompressor *decompressor, DecodeCounters *counters)
                : blocks_(std::move(blocks)), icmp_(icmp), decompressor_(decompressor), counters_(counters) {}

            ~RunIterator() override { iter_.Invalidate(Status::OK()); }

            bool Valid() const override { return valid_; }

            void SeekToFirst() override
            {
                valid_ = false;
                for (index_ = 0; index_ < blocks_.size(); ++index_)
                {
                    if (!load(index_))
                        return;
                    iter_.SeekToFirst();
                    if (settle() || !status_.ok())
                        return;
                }
            }

            void Seek(const Slice &target) override
            {
                valid_ = false;
                for (index_ = 0; index_ < blocks_.size(); ++index_)
                {
                    if (!load(index_))
                        return;
                    iter_.Seek(target);
                    if (settle() || !status_.ok())
                        return;
                }
            }

            void Next() override
            {
                iter_.Next();
                if (settle() || !status_.ok())
                    return;
                while (++index_ < blocks_.size())
                {
                    const bool new_file = blocks_[index_].file != blocks_[index_ - 1].file;
                    std::string boundary;
                    if (new_file)
                    {
                        iter_.SeekToLast();
                        if (iter_.Valid())
                            boundary.assign(iter_.key().data(), iter_.key().size());
                    }
                    if (!load(index_))
                        return;
                    iter_.SeekToFirst();
                    if (settle())
                    {
                        if (!boundary.empty() && icmp_->Compare(Slice(boundary), iter_.key()) >= 0)
                            fail(Status::NotSupported("rocksdb_merge: files of one input level overlap"));
                        return;
                    }
                    if (!status_.ok())
                        return;
                }
            }

            void SeekToLast() override { fail(Status::NotSupported("rocksdb_merge: backward iteration")); }
            void SeekForPrev(const Slice &) override { fail(Status::NotSupported("rocksdb_merge: backward iteration")); }
            void Prev() override { fail(Status::NotSupported("rocksdb_merge: backward iteration")); }
            Slice key() const override { return iter_.key(); }
            Slice value() const override { return iter_.value(); }
            Status status() const override { return status_; }

        private:
            void fail(Status status)
            {
                status_ = std::move(status);
                valid_ = false;
            }

            // Whether the block iterator is on an accepted entry; records its error if it failed.
            bool settle()
            {
                if (iter_.Valid())
                {
                    const Slice key = iter_.key();
                    if (key.size() < 8)
                    {
                        fail(Status::Corruption("rocksdb_merge: internal key too short"));
                        return false;
                    }
                    const auto type = static_cast<rocksdb::ValueType>(key[key.size() - 8]);
                    if (type != rocksdb::kTypeValue && type != rocksdb::kTypeDeletion)
                    {
                        fail(Status::NotSupported("rocksdb_merge supports only Put and Delete entries"));
                        return false;
                    }
                    valid_ = true;
                    return true;
                }
                valid_ = false;
                if (!iter_.status().ok())
                    status_ = iter_.status();
                return false;
            }

            // Verifies and decodes block index into block_, as BlockFetcher does for a compaction
            // read (checksum, then decompression); the previous block stays alive until the next
            // load, so slices of the entry before a block switch remain valid.
            bool load(std::size_t index)
            {
                const auto &block = blocks_[index];
                const auto stored = rocksdb::DecodeFixed32(block.data + block.size + 1) - block.checksum_modifier;
                if (rocksdb::ComputeBuiltinChecksum(rocksdb::kCRC32c, block.data, block.size + 1) != stored)
                {
                    fail(Status::Corruption("rocksdb_merge: block checksum mismatch"));
                    return false;
                }
                const auto type = static_cast<rocksdb::CompressionType>(block.data[block.size]);
                rocksdb::BlockContents contents;
                if (type == rocksdb::kNoCompression)
                {
                    contents = rocksdb::BlockContents(Slice(block.data, block.size));
                }
                else
                {
                    auto status = rocksdb::DecompressSerializedBlock(block.data, block.size, type, *decompressor_,
                                                                     &contents, immutable_options());
                    if (!status.ok())
                    {
                        fail(status.IsCorruption() ? status : Status::Corruption(status.ToString()));
                        return false;
                    }
                }
                ++counters_->blocks;
                counters_->decoded_bytes += contents.data.size();
                iter_.Invalidate(Status::OK());
                previous_ = std::move(block_);
                block_ = std::make_unique<rocksdb::Block>(std::move(contents));
                block_->NewDataIterator(icmp_->user_comparator(), rocksdb::kDisableGlobalSequenceNumber, &iter_);
                return true;
            }

            std::vector<RunBlock> blocks_;
            const rocksdb::InternalKeyComparator *icmp_;
            rocksdb::Decompressor *decompressor_;
            DecodeCounters *counters_;
            std::size_t index_ = 0;
            bool valid_ = false;
            Status status_;
            std::unique_ptr<rocksdb::Block> previous_;
            std::unique_ptr<rocksdb::Block> block_;
            rocksdb::DataBlockIter iter_;
        };

        // What CompactionIterator asks of the compaction, answered from the request.
        // KeyNotExistsBeyondOutputLevel is Compaction::KeyNotExistsBeyondOutputLevel over the
        // request's merged ranges of the files below the output level.
        class RequestCompaction final : public rocksdb::CompactionIterator::CompactionProxy
        {
        public:
            RequestCompaction(int level, bool bottommost, const rocksdb::CompactionOutputSpec *beyond)
                : level_(level), bottommost_(bottommost), beyond_(beyond) {}

            int level() const override { return level_; }
            bool KeyNotExistsBeyondOutputLevel(const Slice &user_key, std::vector<std::size_t> *) const override
            {
                if (bottommost_)
                    return true;
                if (beyond_ == nullptr)
                    return false;
                const auto &ranges = beyond_->beyond_ranges;
                auto after = std::upper_bound(ranges.begin(), ranges.end(), user_key,
                                              [](const Slice &key, const auto &range) {
                                                  return key.compare(Slice(range.first)) < 0;
                                              });
                if (after == ranges.begin())
                    return true;
                --after;
                return user_key.compare(Slice(after->second)) > 0;
            }
            bool bottommost_level() const override { return bottommost_; }
            int number_levels() const override { return 1; }
            Slice GetLargestUserKey() const override { return Slice(); }
            bool allow_ingest_behind() const override { return false; }
            bool allow_mmap_reads() const override { return false; }
            bool enable_blob_garbage_collection() const override { return false; }
            double blob_garbage_collection_age_cutoff() const override { return 0; }
            std::uint64_t blob_compaction_readahead_size() const override { return 0; }
            const rocksdb::Version *input_version() const override { return nullptr; }
            bool DoesInputReferenceBlobFiles() const override { return false; }
            const rocksdb::Compaction *real_compaction() const override { return nullptr; }
            bool SupportsPerKeyPlacement() const override { return false; }

        private:
            int level_;
            bool bottommost_;
            const rocksdb::CompactionOutputSpec *beyond_;
        };

        // LsmTtlCompactionFilter with "now" fixed to the request's (the client's filter reads it
        // once per job for offloaded compactions).
        class FixedTimeTtlFilter final : public rocksdb::CompactionFilter
        {
        public:
            FixedTimeTtlFilter(std::uint32_t offset, std::uint64_t ttl, std::uint64_t now) : filter_(offset, ttl), now_(now) {}
            bool Filter(int, const Slice &, const Slice &value, std::string *, bool *) const override
            {
                return filter_.Expired(value, now_);
            }
            const char *Name() const override { return filter_.Name(); }

        private:
            rocksdb::LsmTtlCompactionFilter filter_;
            std::uint64_t now_;
        };

        // The RocksDB input stack of one merge: run iterators, merging iterator, bounds.
        struct MergeInput
        {
            rocksdb::InternalKeyComparator icmp{rocksdb::BytewiseComparator()};
            std::shared_ptr<rocksdb::Decompressor> decompressor;
            DecodeCounters counters;
            std::unique_ptr<rocksdb::InternalIterator> merged;
            std::unique_ptr<rocksdb::ClippingIterator> clip;
            std::string start_key, end_key;
            Slice start_slice, end_slice;
            rocksdb::InternalIterator *input = nullptr;
            int start_level = 0;
        };

        void open_input(const rocksdb::CompactionMergeRequest &request, const char *serialized, MergeInput *in)
        {
            in->decompressor = rocksdb::GetBuiltinV2CompressionManager()->GetDecompressor();
            std::vector<std::vector<RunBlock>> runs;
            int previous_level = -1;
            std::uint64_t offset = 0;
            in->start_level = request.files.empty() ? 0 : request.files.front().level;
            for (std::size_t index = 0; index < request.files.size(); ++index)
            {
                const auto &file = request.files[index];
                in->start_level = std::min(in->start_level, file.level);
                // Every L0 file is a sorted run; the files of a deeper level together form one.
                if (runs.empty() || file.level <= 0 || file.level != previous_level)
                    runs.emplace_back();
                previous_level = file.level;
                for (const auto &block : file.blocks)
                {
                    runs.back().push_back({serialized + offset, block.size, block.checksum_modifier, index});
                    offset += block.size + kTrailer;
                }
            }
            std::vector<rocksdb::InternalIterator *> children;
            for (auto &run : runs)
                if (!run.empty())
                    children.push_back(new RunIterator(std::move(run), &in->icmp, in->decompressor.get(), &in->counters));
            std::vector<std::pair<std::unique_ptr<rocksdb::TruncatedRangeDelIterator>,
                                  std::unique_ptr<rocksdb::TruncatedRangeDelIterator> **>>
                tombstones(children.size());
            in->merged.reset(rocksdb::NewCompactionMergingIterator(&in->icmp, children.data(),
                                                                   static_cast<int>(children.size()), tombstones));
            in->input = in->merged.get();
            // Subcompaction bounds as CompactionJob::CreateInputIterator sets them.
            if (request.has_start || request.has_end)
            {
                if (request.has_start)
                {
                    in->start_key = rocksdb::InternalKey(request.start_user_key, rocksdb::kMaxSequenceNumber,
                                                         rocksdb::kValueTypeForSeek).Encode().ToString();
                    in->start_slice = Slice(in->start_key);
                }
                if (request.has_end)
                {
                    in->end_key = rocksdb::InternalKey(request.end_user_key, rocksdb::kMaxSequenceNumber,
                                                       rocksdb::kValueTypeForSeek).Encode().ToString();
                    in->end_slice = Slice(in->end_key);
                }
                in->clip = std::make_unique<rocksdb::ClippingIterator>(
                    in->merged.get(), request.has_start ? &in->start_slice : nullptr,
                    request.has_end ? &in->end_slice : nullptr, &in->icmp);
                in->input = in->clip.get();
            }
        }

        // CompactionIterator over a request's input, with the collaborators CompactionJob gives it.
        struct Compactor
        {
            Compactor(MergeInput *in, std::vector<rocksdb::SequenceNumber> snapshot_list,
                      rocksdb::SequenceNumber earliest_snapshot, rocksdb::SequenceNumber preserve_seqno_after,
                      std::unique_ptr<RequestCompaction> compaction, const rocksdb::CompactionFilter *filter)
                : snapshots(std::move(snapshot_list)),
                  merge(rocksdb::Env::Default(), rocksdb::BytewiseComparator(), nullptr, filter, nullptr, false,
                        rocksdb::kMaxSequenceNumber, nullptr, compaction->level()),
                  range_del(&in->icmp, snapshots),
                  iter(in->input, rocksdb::BytewiseComparator(), &merge, rocksdb::kMaxSequenceNumber, &snapshots,
                       earliest_snapshot, rocksdb::kMaxSequenceNumber, rocksdb::kMaxSequenceNumber, nullptr,
                       rocksdb::Env::Default(), false, &range_del, nullptr, false, true, canceled,
                       std::move(compaction), true, filter, nullptr, nullptr, nullptr, preserve_seqno_after)
            {
            }

            Status finish_status() const
            {
                if (!iter.status().ok())
                    return iter.status();
                return iter.InputStatus();
            }

            std::vector<rocksdb::SequenceNumber> snapshots;
            std::atomic<bool> canceled{false};
            rocksdb::MergeHelper merge;
            rocksdb::CompactionRangeDelAggregator range_del;
            rocksdb::CompactionIterator iter;
        };

        struct BuiltBuffers
        {
            std::vector<rocksdb::CompactionBuiltBlock> blocks;
            std::string contents;
            std::string keys;
            std::vector<std::uint64_t> hashes;
        };

        // Output buffers are reused across requests: a fresh multi-hundred-MiB reservation per
        // request costs page faults and kernel page clearing on every job. A released buffer keeps
        // its capacity; at most kPooledBuffers are kept (LSM_ROCKSDB_MERGE_POOL=0 disables reuse).
        constexpr std::size_t kPooledBuffers = 64;

        class BufferPool
        {
        public:
            std::shared_ptr<BuiltBuffers> acquire()
            {
                std::unique_ptr<BuiltBuffers> buffers;
                if (enabled_)
                {
                    const std::lock_guard lock(mutex_);
                    if (!free_.empty())
                    {
                        buffers = std::move(free_.back());
                        free_.pop_back();
                    }
                }
                if (!buffers)
                    buffers = std::make_unique<BuiltBuffers>();
                return std::shared_ptr<BuiltBuffers>(buffers.release(), [this](BuiltBuffers *released) {
                    std::unique_ptr<BuiltBuffers> owned(released);
                    if (!enabled_)
                        return;
                    owned->blocks.clear();
                    owned->contents.clear();
                    owned->keys.clear();
                    owned->hashes.clear();
                    const std::lock_guard lock(mutex_);
                    if (free_.size() < kPooledBuffers)
                        free_.push_back(std::move(owned));
                });
            }

        private:
            const bool enabled_ = [] {
                const char *setting = std::getenv("LSM_ROCKSDB_MERGE_POOL");
                return setting == nullptr || std::string(setting) != "0";
            }();
            std::mutex mutex_;
            std::vector<std::unique_ptr<BuiltBuffers>> free_;
        };

        BufferPool &buffer_pool()
        {
            static auto *pool = new BufferPool; // never destroyed: replies may outlive static teardown
            return *pool;
        }

        struct OutputTotals
        {
            std::uint64_t entries = 0;
            std::uint64_t deletions = 0;
            std::uint64_t key_bytes = 0;
            std::uint64_t value_bytes = 0;
        };

        // Built output: CompactionIterator with every rule of the compaction, then RocksDB's data
        // block building and compression. *built is false (and *output untouched) if an output
        // entry is not a Put or Delete or its user key exceeds the contract's limit.
        Status build_blocks(const rocksdb::CompactionMergeRequest &request, std::uint64_t input_bytes, MergeInput *in,
                            std::unique_ptr<rocksdb::CompactionMergedInput> *output, bool *built, MergeRunStats *stats)
        {
            *built = false;
            const auto &spec = request.output;
            std::unique_ptr<FixedTimeTtlFilter> filter;
            if (spec.ttl)
                filter = std::make_unique<FixedTimeTtlFilter>(spec.ttl_offset, spec.ttl_duration, spec.ttl_now);
            const auto earliest_snapshot = spec.earliest_snapshot_seq;
            // CompactionJob's preserve_seqno_after_ (never above the earliest snapshot), which the
            // request carries as the zeroing limit.
            const auto preserve_seqno_after = std::min(spec.earliest_snapshot, earliest_snapshot);
            Compactor compactor(in, request.snapshots, earliest_snapshot, preserve_seqno_after,
                                std::make_unique<RequestCompaction>(in->start_level, spec.bottommost,
                                                                    spec.check_beyond_ranges ? &spec : nullptr),
                                filter.get());
            auto &c_iter = compactor.iter;

            auto buffers = buffer_pool().acquire();
            buffers->contents.reserve(input_bytes + input_bytes / 4 + 4096);
            rocksdb::BlockBuilder builder(static_cast<int>(spec.restart_interval), true, false,
                                          rocksdb::BlockBasedTableOptions::kDataBlockBinarySearch, 0.75, 0, true, false,
                                          false, nullptr, -1.0);
            std::unique_ptr<rocksdb::FlushBlockPolicy> policy(rocksdb::FlushBlockBySizePolicyFactory::NewFlushBlockPolicy(
                spec.block_bytes, static_cast<int>(spec.block_size_deviation), builder));
            std::unique_ptr<rocksdb::Compressor> compressor;
            rocksdb::Compressor::ManagedWorkingArea working_area;
            if (spec.zstd || spec.lz4)
            {
                rocksdb::CompressionOptions options;
                options.max_compressed_bytes_per_kb = static_cast<int>(spec.max_compressed_bytes_per_kb);
                auto basic = rocksdb::GetBuiltinV2CompressionManager()->GetCompressor(
                    options, spec.zstd ? rocksdb::kZSTD : rocksdb::kLZ4Compression);
                if (!basic)
                    return Status::NotSupported("rocksdb_merge: compression type is not available");
                compressor = basic->CloneMaybeSpecialized(rocksdb::CacheEntryRole::kDataBlock,
                                                          rocksdb::Compressor::DictDisabled{});
                working_area = compressor->ObtainWorkingArea();
            }
            std::unique_ptr<char[]> compressed;
            std::size_t compressed_capacity = 0;

            rocksdb::CompactionBuiltBlock block;
            std::string first_key, last_key;
            OutputTotals totals;
            Status status;
            const auto finish_block = [&]() -> Status {
                const Slice raw = builder.Finish();
                block.uncompressed_bytes = static_cast<std::uint32_t>(raw.size());
                Slice contents = raw;
                auto type = rocksdb::kNoCompression;
                if (compressor && raw.size() < static_cast<std::size_t>(INT_MAX))
                {
                    std::size_t size = static_cast<std::size_t>(
                        (static_cast<std::uint64_t>(spec.max_compressed_bytes_per_kb) * raw.size()) >> 10);
                    if (size > compressed_capacity)
                    {
                        compressed_capacity = std::max(size, compressed_capacity * 2);
                        compressed.reset(new char[compressed_capacity]);
                    }
                    auto compress_status = compressor->CompressBlock(raw, compressed.get(), &size, &type, &working_area);
                    if (!compress_status.ok())
                        return compress_status;
                    if (type != rocksdb::kNoCompression)
                        contents = Slice(compressed.get(), size);
                }
                const char type_byte = static_cast<char>(type);
                block.compressed = static_cast<unsigned char>(type_byte);
                block.checksum = rocksdb::ComputeBuiltinChecksumWithLastByte(rocksdb::kCRC32c, contents.data(),
                                                                             contents.size(), type_byte);
                block.contents_offset = buffers->contents.size();
                block.contents_bytes = static_cast<std::uint32_t>(contents.size());
                buffers->contents.append(contents.data(), contents.size());
                // Room for the block trailer, filled in place by the table builder.
                buffers->contents.append(rocksdb::kBuiltTrailerGap, '\0');
                block.keys_offset = buffers->keys.size();
                block.first_key_bytes = static_cast<std::uint32_t>(first_key.size());
                block.last_key_bytes = static_cast<std::uint32_t>(last_key.size());
                buffers->keys.append(first_key);
                buffers->keys.append(last_key);
                block.hash_count = static_cast<std::uint32_t>(buffers->hashes.size() - block.hash_offset);
                buffers->blocks.push_back(block);
                builder.Reset();
                return Status::OK();
            };

            // CompactionJob positions the input before CompactionIterator::SeekToFirst.
            in->input->SeekToFirst();
            for (c_iter.SeekToFirst(); status.ok() && c_iter.Valid(); c_iter.Next())
            {
                if (c_iter.IsDeleteRangeSentinelKey())
                    continue;
                const Slice &key = c_iter.key();
                const Slice &value = c_iter.value();
                const auto &ikey = c_iter.ikey();
                if ((ikey.type != rocksdb::kTypeValue && ikey.type != rocksdb::kTypeDeletion) ||
                    ikey.user_key.size() > kMaxBuiltUserKeyBytes)
                    return Status::OK();
                const bool chunk_start = totals.entries % rocksdb::CompactionOutputSpec::kBuiltOutputChunkEntries == 0;
                const bool boundary = totals.entries > 0 &&
                                      (!spec.cut_smallest.empty() || !spec.cut_largest.empty()) &&
                                      grandparent_boundary(spec, rocksdb::ExtractUserKey(Slice(last_key)), ikey.user_key);
                if (!builder.empty() && (chunk_start || boundary || policy->Update(key, value)))
                    status = finish_block();
                if (!status.ok())
                    break;
                if (builder.empty())
                {
                    block = {};
                    block.smallest_seqno = ~0ULL;
                    block.hash_offset = buffers->hashes.size();
                    first_key.assign(key.data(), key.size());
                }
                if (spec.filter_hashes &&
                    (totals.entries == 0 || rocksdb::ExtractUserKey(Slice(last_key)) != ikey.user_key))
                    buffers->hashes.push_back(rocksdb::GetSliceHash64(ikey.user_key));
                builder.AddWithLastKey(key, value, Slice(last_key));
                last_key.assign(key.data(), key.size());
                ++block.entries;
                block.raw_key_bytes += key.size();
                block.raw_value_bytes += value.size();
                block.deletions += ikey.type == rocksdb::kTypeDeletion;
                block.smallest_seqno = std::min<std::uint64_t>(block.smallest_seqno, ikey.sequence);
                block.largest_seqno = std::max<std::uint64_t>(block.largest_seqno, ikey.sequence);
                ++totals.entries;
                totals.key_bytes += key.size();
                totals.value_bytes += value.size();
            }
            if (status.ok())
                status = compactor.finish_status();
            if (status.ok() && !builder.empty())
                status = finish_block();
            if (!status.ok())
                return status;

            // With built output nothing reaches the client's CompactionIterator: the client adds
            // dropped plus the blocks' entries and raw bytes to the job's input statistics, so
            // dropped carries the rest of CompactionIterator's input totals (and every input
            // deletion, which the client takes only from dropped).
            const auto &input_stats = c_iter.iter_stats();
            rocksdb::CompactionMergeDropped dropped;
            dropped.entries = c_iter.NumInputEntryScanned() - totals.entries;
            dropped.deletions = input_stats.num_input_deletion_records;
            dropped.key_bytes = input_stats.total_input_raw_key_bytes - totals.key_bytes;
            dropped.value_bytes = input_stats.total_input_raw_value_bytes - totals.value_bytes;

            rocksdb::CompactionBuiltOutput result;
            result.blocks = buffers->blocks.data();
            result.block_count = buffers->blocks.size();
            result.contents = buffers->contents.data();
            result.contents_capacity = buffers->contents.size();
            result.keys = buffers->keys.data();
            result.hashes = buffers->hashes.data();
            result.entries = totals.entries;
            stats->entries = totals.entries;
            stats->dropped = dropped.entries;
            stats->built_blocks = buffers->blocks.size();
            stats->built_bytes = buffers->contents.size() - buffers->blocks.size() * rocksdb::kBuiltTrailerGap;
            *output = std::make_unique<BuiltMergedInput>(std::move(buffers), result, dropped);
            *built = true;
            return Status::OK();
        }

        // Entry stream: the merged input, without the versions hidden in their snapshot stripe
        // when drop_hidden is set (CompactionIterator with no compaction-specific rules: not
        // bottommost, every key may exist below the output level, no filter).
        Status stream_entries(const rocksdb::CompactionMergeRequest &request, MergeInput *in,
                              std::unique_ptr<rocksdb::CompactionMergedInput> *output, MergeRunStats *stats)
        {
            auto packed = std::make_shared<std::string>();
            std::vector<MergedEntry> entries;
            OutputTotals totals;
            const auto add = [&](const Slice &key, const Slice &value) {
                entries.push_back({packed->size(), static_cast<std::uint32_t>(key.size()),
                                   static_cast<std::uint32_t>(value.size())});
                packed->append(key.data(), key.size());
                packed->append(value.data(), value.size());
                ++totals.entries;
                totals.deletions += rocksdb::ExtractValueType(key) == rocksdb::kTypeDeletion;
                totals.key_bytes += key.size();
                totals.value_bytes += value.size();
            };
            rocksdb::CompactionMergeDropped dropped;
            if (request.drop_hidden)
            {
                const auto earliest =
                    request.snapshots.empty() ? rocksdb::kMaxSequenceNumber : request.snapshots.front();
                Compactor compactor(in, request.snapshots, earliest, earliest,
                                    std::make_unique<RequestCompaction>(in->start_level, false, nullptr), nullptr);
                auto &c_iter = compactor.iter;
                in->input->SeekToFirst();
                for (c_iter.SeekToFirst(); c_iter.Valid(); c_iter.Next())
                    if (!c_iter.IsDeleteRangeSentinelKey())
                        add(c_iter.key(), c_iter.value());
                auto status = compactor.finish_status();
                if (!status.ok())
                    return status;
                const auto &input_stats = c_iter.iter_stats();
                dropped.entries = c_iter.NumInputEntryScanned() - totals.entries;
                dropped.deletions = input_stats.num_input_deletion_records - totals.deletions;
                dropped.key_bytes = input_stats.total_input_raw_key_bytes - totals.key_bytes;
                dropped.value_bytes = input_stats.total_input_raw_value_bytes - totals.value_bytes;
            }
            else
            {
                for (in->input->SeekToFirst(); in->input->Valid(); in->input->Next())
                    add(in->input->key(), in->input->value());
                if (!in->input->status().ok())
                    return in->input->status();
            }
            stats->entries = totals.entries;
            stats->dropped = dropped.entries;
            std::shared_ptr<const char> data(packed, packed->data());
            *output = std::make_unique<PackedMergedInput>(std::move(data), std::move(entries), dropped);
            return Status::OK();
        }
    }

    rocksdb::Status execute_rocksdb_merge(const rocksdb::CompactionMergeRequest &request,
                                          std::unique_ptr<rocksdb::CompactionMergedInput> *output, MergeRunStats *stats)
    {
        const auto read_started = std::chrono::steady_clock::now();
        const auto input_bytes = merge_serialized_bytes(request);
        // A compaction server's blocks arrive in request order and are read in place.
        const char *serialized = nullptr;
        std::string owned;
        if (const auto *preloaded = PreloadedMergeBlocks::current())
        {
            if (preloaded->bytes() != input_bytes)
                return rocksdb::Status::Corruption("preloaded merge input has the wrong size");
            serialized = preloaded->data();
        }
        else
        {
            owned.resize(input_bytes);
            std::vector<std::uint64_t> offsets;
            auto status = read_merge_blocks(request, owned.data(), &offsets);
            if (!status.ok())
                return status;
            serialized = owned.data();
        }
        const auto compute_started = std::chrono::steady_clock::now();
        MergeRunStats local;
        MergeRunStats &run = stats != nullptr ? *stats : local;
        rocksdb::Status status;
        bool built = false;
        DecodeCounters counters;
        if (request.output.enabled)
        {
            MergeInput in;
            open_input(request, serialized, &in);
            status = build_blocks(request, input_bytes, &in, output, &built, &run);
            counters = in.counters;
        }
        if (status.ok() && !built)
        {
            MergeInput in;
            open_input(request, serialized, &in);
            status = stream_entries(request, &in, output, &run);
            counters.blocks += in.counters.blocks;
            counters.decoded_bytes += in.counters.decoded_bytes;
        }
        if (!status.ok())
            return status;
        run.blocks = counters.blocks;
        run.input_bytes = input_bytes;
        run.decoded_bytes = counters.decoded_bytes;
        run.read_ns = static_cast<std::uint64_t>(
            std::chrono::duration_cast<std::chrono::nanoseconds>(compute_started - read_started).count());
        run.device_ns = 0;
        return rocksdb::Status::OK();
    }
}
