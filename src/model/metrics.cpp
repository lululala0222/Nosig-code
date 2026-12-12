#include "model/metrics.hpp"
namespace nosig {
nlohmann::json aggregate_metrics(std::span<const LpCounters> counters, const ObsTotals& obs,
                                 std::uint64_t events, sim_time_t lookahead, sim_time_t end,
                                 std::uint64_t live_pairs) {
  LpCounters total;
  for (const auto& c : counters) { // caller supplies LP-id order, including floating sums
#define NOSIG_ADD_COUNT(name) total.name += c.name;
    NOSIG_LP_COUNTS(NOSIG_ADD_COUNT)
#undef NOSIG_ADD_COUNT
    for (int i = 0; i < kNumEventTypes; ++i) total.events_by_type[i] += c.events_by_type[i];
    total.naive_sum += c.naive_sum;
    total.naive_n += c.naive_n;
  }
  nlohmann::json counts = nlohmann::json::object(), types = nlohmann::json::object();
#define NOSIG_JSON_COUNT(name) counts[#name] = total.name;
  NOSIG_LP_COUNTS(NOSIG_JSON_COUNT)
#undef NOSIG_JSON_COUNT
  for (int i = 0; i < kNumEventTypes; ++i) types[to_string(static_cast<EventType>(i))] = total.events_by_type[i];
  counts["events_by_type"] = types;
  counts["delivered_pairs"] = obs.delivered_pairs;
  counts["delivered_both"] = obs.delivered_both;
  counts["finalized_pairs"] = obs.finalized;
  counts["sifted_bits"] = obs.sifted_bits;
  counts["naive_reads"] = total.naive_n;
  auto mean = [](double sum, std::uint64_t n) -> nlohmann::json {
    return n ? nlohmann::json(sum / static_cast<double>(n)) : nlohmann::json(nullptr);
  };
  return {{"counts", counts}, {"outcomes", {
    {"sifted_errors", obs.sifted_errors}, {"qber", mean(static_cast<double>(obs.sifted_errors), obs.sifted_bits)},
    {"fidelity_deferred_mean", mean(obs.fidelity_sum, obs.delivered_pairs)}, {"fidelity_deferred_n", obs.delivered_pairs},
    {"fidelity_naive_mean", mean(total.naive_sum, total.naive_n)}, {"fidelity_naive_n", total.naive_n}}},
    {"derived", {{"events_per_window", static_cast<double>(events) * static_cast<double>(lookahead) / static_cast<double>(end)},
                 {"live_pairs_end", live_pairs}, {"coincidence_rate_hz", static_cast<double>(total.pairs_created) / pair_ops::seconds(end)}}}};
}
} // namespace nosig
