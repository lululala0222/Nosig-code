#pragma once
#include <array>
#include <span>
#include <nlohmann/json.hpp>
#include "engine/event.hpp"
#include "store/pair_store.hpp"
namespace nosig {
#define NOSIG_LP_COUNTS(X) \
 X(pairs_created) X(arrivals) X(measured) X(stored) X(discards_no_memory) \
 X(discards_cutoff) X(discards_swap_failed) X(swaps_attempted) X(swaps_succeeded) X(delivered_halves)
struct LpCounters {
  std::array<std::uint64_t, kNumEventTypes> events_by_type{};
#define NOSIG_DECLARE_COUNT(name) std::uint64_t name = 0;
  NOSIG_LP_COUNTS(NOSIG_DECLARE_COUNT)
#undef NOSIG_DECLARE_COUNT
  double naive_sum = 0;
  std::uint64_t naive_n = 0;
};
nlohmann::json aggregate_metrics(std::span<const LpCounters> counters, const ObsTotals& obs,
                                 std::uint64_t events, sim_time_t lookahead, sim_time_t end,
                                 std::uint64_t live_pairs);
} // namespace nosig
