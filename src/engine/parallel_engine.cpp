#include "engine/parallel_engine.hpp"

#include <algorithm>
#include <cassert>
#include <chrono>
#include <condition_variable>
#include <numeric>
#include <thread>
#include "engine/affinity.hpp"
#include "core/instrument.hpp"

namespace nosig {
namespace {
using Clock = std::chrono::steady_clock;
double seconds(Clock::time_point begin, Clock::time_point end) {
  return std::chrono::duration<double>(end - begin).count();
}
bool radix_backend(const Config& c) {
#ifdef NOSIG_PERF_BINARY_QUEUE
  (void)c;
  return false;
#elif defined(NOSIG_PERF_RADIX_QUEUE)
  (void)c;
  return true;
#else
  // The measured direct workload benefits from the original small binary heaps;
  // memory-mode cutoff queues benefit from radix redistribution instead.
  return c.mode == Mode::Memory;
#endif
}
}  // namespace

ParallelEngine::ParallelEngine(const Options& opt, const Config& c, const ContactPlan& p)
    : threads_(opt.threads), lookahead_(p.lookahead_ns()),
      radix_(radix_backend(c)),
      heap_queues_(radix_ ? 0 : p.num_satellites() + p.num_stations()),
      radix_queues_(radix_ ? p.num_satellites() + p.num_stations() : 0),
      load_(p.num_satellites() + p.num_stations()),
      workers_(threads_), scheduler_(opt.sched, threads_, p, c.engine, opt.oracle_load),
      barrier_(threads_, c.engine.spin_iters) {
  if (lookahead_ <= 0) throw std::invalid_argument("parallel engine requires positive lookahead");
  if (opt.pin) {
    cpus_ = physical_cpus();
    if (static_cast<std::size_t>(threads_) > cpus_.size())
      throw std::runtime_error("--threads exceeds available physical cores (" +
                               std::to_string(cpus_.size()) + "); use --no-pin to oversubscribe");
    cpus_.resize(threads_);
  }
  for (auto& q : heap_queues_) q.reserve(128);
  for (auto& q : radix_queues_) q.reserve(128);
  for (auto& w : workers_) {
    w.samples.reserve(static_cast<std::size_t>(p.sim_time_ns()/lookahead_/100+1));
    w.outbox.resize(threads_);
    for (auto& bucket : w.outbox) bucket.events.reserve(256);
  }
}

void ParallelEngine::push(const Event& e) {
  if (radix_) radix_queues_.at(e.dst).push(e);
  else heap_queues_.at(e.dst).push(e);
}
template<class Q>
void ParallelEngine::Sink<Q>::push(const Event& e) {
  assert(e.dst < queues_.size());
  if (e.dst == current) queues_[current].push(e);
  else {
    NOSIG_PERF_SCOPE(Outbox);
    assert(e.time >= engine_.window_end_);  // O2: cross-LP sends cannot enter this window
    const auto drain_worker = engine_.scheduler_.sticky()
        ? engine_.scheduler_.owner(e.dst) : static_cast<int>(e.dst % engine_.threads_);
    engine_.workers_[worker_].outbox[drain_worker].events.push_back(e);
  }
}
void ParallelEngine::remember_error() {
  std::lock_guard<std::mutex> guard(error_mutex_);
  if (!error_) error_ = std::current_exception();
}
void ParallelEngine::set_window(sim_time_t minimum, sim_time_t end) {
  stop_ = minimum >= end;
  // Avoid overflow even for the empty-queue sentinel kTimeNever.
  window_end_ = stop_ || lookahead_ >= end - minimum ? end : minimum + lookahead_;
}

template<class Q>
void ParallelEngine::worker_loop_impl(int w, std::vector<std::unique_ptr<Lp>>& lps,
                                      PairStore& store, sim_time_t end, std::vector<Q>& queues) {
  auto& state = workers_[w];
  Sink<Q> sink(*this, queues, w);
  LpContext ctx{&sink, &store, w, nullptr};
  while (!stop_) {
    const auto events_before = state.events;
#ifndef NOSIG_NO_INSTR
    state.active_lps = 0;
    state.max_lp_events = 0;
#endif
    auto begin = PhaseClock::now();
    try {
      const auto process = [&](lp_id_t id) {
#ifdef NOSIG_PERF_PROFILE
        // Classify before starting the span; the original queue check remains inside.
        PerfScope visit(queues[id].min_time()<window_end_ ? PerfPart::ActiveVisit : PerfPart::IdleVisit);
#endif
        sink.current = id;
        auto& queue = queues[id];
        std::uint64_t count = 0;
        while (queue.min_time() < window_end_) {
          const auto e = queue.pop();
          lps[id]->handle(e, ctx);
          ++count;
        }
        if (scheduler_.sticky()) {
          load_[id] += count;
          if (scheduler_.owner(id) != w) state.non_owner_events += count;
        } else load_[id] = count;
        state.events += count;
#ifndef NOSIG_NO_INSTR
        state.active_lps += count != 0;
        state.max_lp_events = std::max(state.max_lp_events,count);
#endif
      };
      if (scheduler_.sticky()) {
        for (int offset = 0; offset < threads_; ++offset) {
          const int owner = (w + offset) % threads_;
          for (;;) {
            const auto chunk = [&] { NOSIG_PERF_SCOPE(Claim); return scheduler_.claim(owner); }();
            if (chunk.empty()) break;
            if (owner != w) state.stolen_lps += chunk.size();
            for (auto id : chunk) process(id);
          }
        }
      } else if (scheduler_.dynamic()) {
        for (;;) {
          const auto chunk = [&] { NOSIG_PERF_SCOPE(Claim); return scheduler_.claim(); }();
          if (chunk.empty()) break;
          for (auto id : chunk) process(id);
        }
      } else {
        for (auto id : scheduler_.placement(w)) process(id);
      }
    } catch (...) { remember_error(); }
    auto now = PhaseClock::now();
    const auto phase_a = elapsed(begin, now);
    state.phase.event += phase_a;
#ifndef NOSIG_NO_INSTR
    state.round_events = state.events-events_before;
    state.round_phase_a_s = phase_a;
    if (round_ % 100 == 0) state.samples.push_back({round_,state.round_events,state.active_lps,phase_a});
#else
    (void)events_before;
#endif
    begin = now;
    barrier_.wait();
    now = PhaseClock::now();
    state.phase.barrier += elapsed(begin, now);
    begin = now;
    try {
      for (auto& sender : workers_) {
        auto& bucket = sender.outbox[w].events;
        for (const auto& e : bucket) queues[e.dst].push(e);
        bucket.clear();
      }
    } catch (...) { remember_error(); }
    now = PhaseClock::now();
    state.phase.drain += elapsed(begin, now);
    begin = now;
    try { store.barrier_phase(w); } catch (...) { remember_error(); }
    now = PhaseClock::now();
    state.phase.observe += elapsed(begin, now);
    begin = now;
    state.minimum = kTimeNever;
    {
      NOSIG_PERF_SCOPE(MinScan);
      if (scheduler_.sticky()) {
        for (auto id : scheduler_.placement(w))
          state.minimum = std::min(state.minimum, queues[id].min_time());
      } else {
        for (std::size_t id = w; id < queues.size(); id += threads_)
          state.minimum = std::min(state.minimum, queues[id].min_time());
      }
    }
    now = PhaseClock::now();
    state.phase.drain += elapsed(begin, now);
    begin = now;
    double serial_s = 0;
    barrier_.wait([&] {
      const auto serial_begin = PhaseClock::now();
#ifndef NOSIG_NO_INSTR
      std::uint64_t total=0, maximum=0, max_lp=0;
      double max_phase_a=0;
      for (const auto& worker : workers_) {
        total += worker.round_events;
        maximum = std::max(maximum,worker.round_events);
        max_lp = std::max(max_lp,worker.max_lp_events);
        active_lps_sum_ += worker.active_lps;
        max_phase_a = std::max(max_phase_a,worker.round_phase_a_s);
        worker_phase_a_sum_ += worker.round_phase_a_s;
      }
      max_worker_events_sum_ += maximum;
      max_lp_events_sum_ += max_lp;
      max_worker_phase_a_sum_ += max_phase_a;
      round_events_min_ = std::min(round_events_min_,total);
      round_events_max_ = std::max(round_events_max_,total);
#endif
      auto minimum = kTimeNever;
      for (const auto& worker : workers_) minimum = std::min(minimum, worker.minimum);
      ++round_;
      set_window(minimum, end);
      // All error writers have arrived, so reading the exception here is synchronized.
      if (error_) stop_ = true;
      if (!stop_) scheduler_.next_round(load_, round_);
      serial_s = elapsed(serial_begin, PhaseClock::now());
    });
    now = PhaseClock::now();
    state.phase.sched += serial_s;
    state.phase.barrier += elapsed(begin, now) - serial_s;
  }
  // Sampling may overestimate a short run; keep the additive phase budget bounded.
  state.wait_unclamped_s = store.wait_s(w);
  state.phase.lock = std::min(state.wait_unclamped_s, state.phase.event);
  state.phase.event -= state.phase.lock;
#ifdef NOSIG_PERF_PROFILE
  state.profile = perf_counters.json();
#endif
}

void ParallelEngine::worker_loop(int w, std::vector<std::unique_ptr<Lp>>& lps,
                                 PairStore& store, sim_time_t end) {
  // Select once per worker; queue operations inside the event loop stay monomorphic.
  if (radix_) worker_loop_impl(w,lps,store,end,radix_queues_);
  else worker_loop_impl(w,lps,store,end,heap_queues_);
}

void ParallelEngine::run(std::vector<std::unique_ptr<Lp>>& lps, PairStore& store,
                          sim_time_t end) {
  const auto setup_begin = Clock::now();
  AffinityGuard restore(pinned());
  auto minimum = kTimeNever;
  const auto scan = [&](const auto& queues) {
    for (const auto& q : queues) minimum = std::min(minimum,q.min_time());
  };
  if (radix_) scan(radix_queues_); else scan(heap_queues_);
  set_window(minimum, end);
  std::mutex launch_mutex;
  std::condition_variable launch_cv;
  bool launched = false, cancelled = false;
  Clock::time_point start;
  const auto run_worker = [&](int w) {
    try { if (pinned()) pin_current_thread(cpus_[w]); } catch (...) { remember_error(); }
    barrier_.wait([&] {
      if (error_) stop_ = true;
      start = Clock::now();
      setup_s_ = seconds(setup_begin, start);
    });
    worker_loop(w, lps, store, end);
    // Worker zero measures the loop, excluding joins and affinity restoration.
    if (w == 0) wall_s_ = seconds(start, Clock::now());
  };
  std::vector<std::thread> threads;
  threads.reserve(threads_ - 1);
  try {
    for (int w = 1; w < threads_; ++w) threads.emplace_back([&, w] {
      {
        std::unique_lock<std::mutex> guard(launch_mutex);
        launch_cv.wait(guard, [&] { return launched || cancelled; });
        if (cancelled) return;
      }
      run_worker(w);
    });
  } catch (...) {
    { std::lock_guard<std::mutex> guard(launch_mutex); cancelled = true; }
    launch_cv.notify_all();
    for (auto& t : threads) t.join();
    throw;
  }
  { std::lock_guard<std::mutex> guard(launch_mutex); launched = true; }
  launch_cv.notify_all();
  run_worker(0);
  for (auto& t : threads) t.join();
  if (error_) std::rethrow_exception(error_);
}
std::uint64_t ParallelEngine::events() const {
  std::uint64_t n = 0;
  for (const auto& w : workers_) n += w.events;
  return n;
}
PhaseTimes ParallelEngine::phase_times() const {
  PhaseTimes p;
  for (const auto& w : workers_) {
    p.event += w.phase.event;
    p.lock += w.phase.lock;
    p.barrier += w.phase.barrier;
    p.drain += w.phase.drain;
    p.observe += w.phase.observe;
    p.sched += w.phase.sched;
  }
  return p;
}
nlohmann::json ParallelEngine::extra() const {
  nlohmann::json times = nlohmann::json::object();
  for (const auto* name : {"event", "lock", "barrier", "drain", "observe", "sched"})
    times[name] = nlohmann::json::array();
  for (const auto& w : workers_) {
    times["event"].push_back(w.phase.event); times["lock"].push_back(w.phase.lock);
    times["barrier"].push_back(w.phase.barrier); times["drain"].push_back(w.phase.drain);
    times["observe"].push_back(w.phase.observe); times["sched"].push_back(w.phase.sched);
  }
  nlohmann::json samples = nlohmann::json::array();
  for (const auto& w : workers_) {
    nlohmann::json values=nlohmann::json::array();
    for (const auto& sample:w.samples) values.push_back({{"window",sample.window},{"events",sample.events},{"active_lps",sample.active_lps},{"phase_a_s",sample.phase_a_s}});
    samples.push_back(std::move(values));
  }
  nlohmann::json result = {{"window_samples",samples},{"instrumented",
#ifdef NOSIG_NO_INSTR
          false
#else
          true
#endif
          },{"queue_header_bytes",radix_ ? sizeof(RadixQueue) : sizeof(HeapQueue)},
          {"queue_kind",radix_ ? "lp-radix" : "binary"},
          {"cpus", cpus_}, {"worker_phase_s", times}, {"resorts", scheduler_.resorts()},
          {"chunk", scheduler_.chunk()}, {"resort_period", scheduler_.period()}};
  if (scheduler_.sticky()) {
    std::uint64_t stolen = 0, non_owner = 0;
    for (const auto& w : workers_) { stolen += w.stolen_lps; non_owner += w.non_owner_events; }
    result["sticky_slack"] = scheduler_.slack();
    result["reassignments"] = scheduler_.resorts();
    result["moved_lps"] = scheduler_.moved_lps();
    result["moved_lps_mean"] = scheduler_.resorts() ? static_cast<double>(scheduler_.moved_lps()) / scheduler_.resorts() : 0.;
    result["stolen_lps"] = stolen;
    result["stolen_lps_mean"] = round_ ? static_cast<double>(stolen) / round_ : 0.;
    result["non_owner_events"] = non_owner;
    result["non_owner_event_fraction"] = events() ? static_cast<double>(non_owner) / events() : 0.;
  }
  for (const auto& w : workers_) result["wait_unclamped_s"].push_back(w.wait_unclamped_s);
#ifndef NOSIG_NO_INSTR
  const double n=static_cast<double>(events());
  result["round_stats"] = {
    {"events_mean",round_ ? n/round_ : 0},
    {"events_min",round_ ? round_events_min_ : 0},{"events_max",round_events_max_},
    {"active_lps_mean",round_ ? static_cast<double>(active_lps_sum_)/round_ : 0},
    {"lp_visits",round_*load_.size()},{"empty_lp_visits",round_*load_.size()-active_lps_sum_},
    {"max_mean_worker_events",n ? threads_*static_cast<double>(max_worker_events_sum_)/n : 0},
    {"max_mean_worker_phase_a",worker_phase_a_sum_ ? threads_*max_worker_phase_a_sum_/worker_phase_a_sum_ : 0},
    {"max_lp_event_fraction",n ? static_cast<double>(max_lp_events_sum_)/n : 0}};
#endif
#ifdef NOSIG_PERF_PROFILE
  for (const auto& w : workers_) result["profile"].push_back(w.profile);
#endif
  return result;
}
std::uint64_t ParallelEngine::pending_arrivals() const {
  const auto count = [](const auto& queues) {
    std::uint64_t n=0;
    for (auto q : queues)
      while (!q.empty()) n += q.pop().type == EventType::PhotonArrival;
    return n;
  };
  return radix_ ? count(radix_queues_) : count(heap_queues_);
}
}  // namespace nosig
