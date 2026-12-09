#pragma once

// Adaptive level-0 compaction trigger for a database whose compaction is offloaded.
//
// Offloaded compaction keeps up so easily that level 0 stays nearly empty, so each L0->L1 merge
// carries little new data and existing data is rewritten more often (higher write amplification).
// In memory that costs nothing; on a busy drive it costs throughput. This controller raises
// RocksDB's level0_file_num_compaction_trigger one step (base, 2x base, 4x base) while the
// database's device stays busy, so compaction batches more data, and lowers it one step while
// the device stays idle, to keep level 0 (and read amplification) small. Stall limits are left
// unchanged. Without a device (tmpfs) the trigger never moves.

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <numeric>
#include <optional>

namespace lsm_lab
{
    class AdaptiveL0Trigger
    {
    public:
        struct Settings
        {
            int base = 4;              // RocksDB's default trigger
            int steps = 2;             // base, 2x base, 4x base
            double raise_at = 0.80;    // mean device utilisation that raises the trigger
            double lower_at = 0.50;    // mean device utilisation that lowers it
            std::size_t raise_window = 5;  // seconds averaged, and minimum seconds between changes
            std::size_t lower_window = 10;
        };

        AdaptiveL0Trigger() : AdaptiveL0Trigger(Settings{}) {}
        explicit AdaptiveL0Trigger(Settings settings) : settings_(settings) {}

        // Records one second's device utilisation (0..1) and returns the trigger to use from now on.
        int observe(double utilisation)
        {
            history_.push_back(utilisation);
            if (history_.size() > std::max(settings_.raise_window, settings_.lower_window))
                history_.pop_front();
            ++since_change_;
            const auto recent = mean(settings_.raise_window);
            const auto longer = mean(settings_.lower_window);
            if (step_ < settings_.steps && since_change_ >= settings_.raise_window && recent &&
                *recent >= settings_.raise_at)
            {
                ++step_;
                since_change_ = 0;
            }
            else if (step_ > 0 && since_change_ >= settings_.lower_window && longer &&
                     *longer <= settings_.lower_at)
            {
                --step_;
                since_change_ = 0;
            }
            return trigger();
        }

        int trigger() const { return settings_.base << step_; }

    private:
        // Mean of the last n seconds; empty with fewer samples.
        std::optional<double> mean(std::size_t n) const
        {
            if (n == 0 || history_.size() < n)
                return std::nullopt;
            return std::accumulate(history_.end() - static_cast<std::ptrdiff_t>(n), history_.end(), 0.0) /
                   static_cast<double>(n);
        }

        Settings settings_;
        std::deque<double> history_;
        std::size_t since_change_ = 0;
        int step_ = 0;
    };
}
