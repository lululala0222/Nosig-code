#pragma once

#include <exception>
#include <mutex>
#include "core/result.hpp"
#include "engine/barrier.hpp"
#include "engine/heap.hpp"
#include "engine/lp_radix_queue.hpp"
#include "engine/lp.hpp"
#include "engine/scheduler.hpp"
#include "store/orderfree_store.hpp"

namespace nosig {
class ParallelEngine final : public EventSink {
 public:
  ParallelEngine(const Options&, const Config&, const ContactPlan&);
  // Initialization only (World seeds the satellite queues through this sink).
  void push(const Event& e) override;
  void run(std::vector<std::unique_ptr<Lp>>&, PairStore&, sim_time_t end);
  std::uint64_t events() const;
  std::uint64_t windows() const { return round_; }
  double wall_s() const { return wall_s_; }
  double setup_s() const { return setup_s_; }
  PhaseTimes phase_times() const;
  nlohmann::json extra() const;
  bool pinned() const { return !cpus_.empty(); }
  std::uint64_t pending_arrivals() const;

 private:
  struct alignas(64) Bucket { std::vector<Event> events; };
  struct alignas(64) Worker {
    std::vector<Bucket> outbox;
    sim_time_t minimum = kTimeNever;
    PhaseTimes phase;
    std::uint64_t events = 0;
    std::uint64_t stolen_lps = 0, non_owner_events = 0;
    double wait_unclamped_s = 0;
#ifndef NOSIG_NO_INSTR
    std::uint64_t round_events = 0, active_lps = 0, max_lp_events = 0;
    double round_phase_a_s = 0;
#endif
#ifdef NOSIG_PERF_PROFILE
    nlohmann::json profile;
#endif
    struct Sample { std::uint64_t window, events, active_lps; double phase_a_s; };
    std::vector<Sample> samples;
  };
  template<class Q> class Sink final : public EventSink {
   public:
    Sink(ParallelEngine& engine, std::vector<Q>& queues, int worker)
        : engine_(engine), queues_(queues), worker_(worker) {}
    void push(const Event&) override;
    lp_id_t current = kNoLp;
   private:
    ParallelEngine& engine_;
    std::vector<Q>& queues_;
    int worker_;
  };
  void remember_error();
  void set_window(sim_time_t minimum, sim_time_t end);
  void worker_loop(int, std::vector<std::unique_ptr<Lp>>&, PairStore&, sim_time_t end);
  template<class Q>
  void worker_loop_impl(int, std::vector<std::unique_ptr<Lp>>&, PairStore&, sim_time_t end,
                        std::vector<Q>& queues);

  int threads_;
  sim_time_t lookahead_, window_end_ = 0;
  bool radix_;
#ifdef NOSIG_PAD_QUEUES
  template<class Q> struct alignas(64) Queue : Q {};
#else
  template<class Q> using Queue = Q;
#endif
  using HeapQueue = Queue<EventHeap>;
  using RadixQueue = Queue<LpRadixQueue>;
  std::vector<HeapQueue> heap_queues_;
  std::vector<RadixQueue> radix_queues_;
  std::vector<std::uint64_t> load_;
  std::vector<Worker> workers_;
  Scheduler scheduler_;
  Barrier barrier_;
  std::vector<int> cpus_;
  std::uint64_t round_ = 0;
  bool stop_ = false;
#ifndef NOSIG_NO_INSTR
  std::uint64_t active_lps_sum_ = 0, max_worker_events_sum_ = 0, max_lp_events_sum_ = 0;
  std::uint64_t round_events_min_ = UINT64_MAX, round_events_max_ = 0;
  double max_worker_phase_a_sum_ = 0, worker_phase_a_sum_ = 0;
#endif
  double wall_s_ = 0;
  double setup_s_ = 0;
  std::mutex error_mutex_;
  std::exception_ptr error_;
};
}  // namespace nosig
