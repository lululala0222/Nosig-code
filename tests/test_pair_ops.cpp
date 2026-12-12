#include <doctest/doctest.h>
#include <csignal>
#include <cstdio>
#include <sys/wait.h>
#include <unistd.h>
#include "quantum_test_util.hpp"
#include "store/pair_state.hpp"
#include "store/serial_store.hpp"
using namespace nosig;
namespace {
PairState state(const DM2& rho, lp_id_t a = 10, lp_id_t b = 11) {
  PairState s; s.rho = rho; s.ep[0].owner = a; s.ep[1].owner = b; return s;
}
}
TEST_CASE("pair_ops: 100000 recorded measurements reproduce collapsing, in both orders, with intervening operations") {
  Rng rng(712, 0);
  const StoreParams params{0.7, true};
  for (int i = 0; i < 100000; ++i) {
    PairState s = state(qtest::random_state(rng));
    DM2 reference = s.rho;
    const int first = (i / 4) % 2, second = 1-first;
    LocalOp a; a.measure = true; a.basis = static_cast<Basis>(rng.below(3));
    a.u_measure = rng.uniform(); a.flip = rng.bernoulli(.1);
    const auto r1 = pair_ops::apply_local(s, first, 10+first, 0, a, params);
    const int bit1 = measure_u(reference, first, a.basis, a.u_measure);
    REQUIRE(r1.outcome == (bit1 ^ a.flip));
    LocalOp b; b.measure = true; b.basis = static_cast<Basis>(rng.below(3));
    b.u_measure = rng.uniform(); b.flip = rng.bernoulli(.1);
    if (i % 4 == 1) {
      s.ep[second].in_memory = true;
      decohere(reference, second, .013, params.t2_s);
    } else if (i % 4 == 2) {
      b.correct = true; b.bsm_outcome = static_cast<std::uint8_t>(i % 4);
      pauli_correct(reference, second, b.bsm_outcome);
    } else if (i % 4 == 3) {
      b.measure = false; b.discard = true;
      discard(reference, second);
    }
    const auto r2 = pair_ops::apply_local(s, second, 10+second, 13'000'000, b, params);
    if (b.measure) {
      const int bit2 = measure_u(reference, second, b.basis, b.u_measure);
      REQUIRE(r2.outcome == (bit2 ^ b.flip));
    }
    REQUIRE(r2.finalized);
    pair_ops::materialize(s, first); pair_ops::materialize(s, second);
    REQUIRE(qtest::max_abs_diff(s.rho, reference) < 1e-12);
  }
}
TEST_CASE("pair_ops: BSM correction on either outer end gives analytic Werner fidelity") {
  for (double f1 : {.25,.71,.98,1.}) for (double f2 : {.25,.83,.99,1.})
    for (int side = 0; side < 2; ++side) for (double u : {.01,.26,.51,.76}) {
      auto p = state(werner(f1), 10, 9), q = state(werner(f2), 9, 11); PairState n;
      const auto r = pair_ops::bsm_merge(p, 1, q, 0, n, 9, 0, u, {0,false});
      LocalOp op; op.correct = true; op.bsm_outcome = static_cast<std::uint8_t>(r.outcome);
      pair_ops::apply_local(n, side, side == 0 ? 10 : 11, 0, op, {0,false});
      CHECK(fidelity_phi_plus(n.rho) == doctest::Approx(f1*f2+(1-f1)*(1-f2)/3).epsilon(1e-12));
    }
}
TEST_CASE("pair_ops: materialized outer measurement has the exact conditional BSM distribution") {
  Rng rng(97,0);
  const auto p0 = qtest::random_state(rng), q0 = qtest::random_state(rng);
  std::vector<double> exact(16);
  for (int a = 0; a < 2; ++a) for (int m = 0; m < 4; ++m) for (int b = 0; b < 2; ++b) {
    DM2 p = p0, n;
    measure_project(p, 0, Basis::X, a);
    bsm_project(p, 1, q0, 0, m, n);
    pauli_correct(n, 1, m);
    exact[8*a+2*m+b] = measure_project(n, 1, Basis::Z, b);
  }
  std::vector<std::uint64_t> hist(16);
  for (int i = 0; i < 100000; ++i) {
    auto p = state(p0,10,9), q = state(q0,9,11); PairState n;
    LocalOp a; a.measure = true; a.basis = Basis::X; a.u_measure = rng.uniform();
    const auto ar = pair_ops::apply_local(p,0,10,0,a,{0,false});
    const double u = rng.uniform();
    const auto m = pair_ops::bsm_merge(p,1,q,0,n,9,0,u,{0,false}).outcome;
    LocalOp b; b.correct = true; b.bsm_outcome = static_cast<std::uint8_t>(m);
    b.measure = true; b.basis = Basis::Z; b.u_measure = rng.uniform();
    const auto br = pair_ops::apply_local(n,1,11,0,b,{0,false});
    ++hist[8*ar.outcome+2*m+br.outcome];
  }
  const auto fit = teststats::chi2_goodness(hist,exact);
  INFO("materialize chi2=" << fit.stat << " dof=" << fit.dof << " p=" << fit.p());
  CHECK(fit.p() > .01);
}
TEST_CASE("pair_ops: forwarding survives two BSMs and memory clocks survive merging") {
  auto p = state(werner(.98),10,9), q = state(werner(.95),9,9), t = state(werner(.9),9,12);
  PairState n, n2;
  p.ep[0].in_memory = q.ep[1].in_memory = true;
  p.ep[0].last_update = 1'000'000; q.ep[1].last_update = 2'000'000;
  auto r = pair_ops::bsm_merge(p,1,q,0,n,9,4'000'000,.6,{1,false});
  CHECK(resolve({&p,0}).pair == &n); CHECK(resolve({&q,1}).qubit == 1);
  CHECK(n.ep[0].last_update == 1'000'000); CHECK(n.ep[1].last_update == 2'000'000);
  LocalOp c; c.correct = true; c.bsm_outcome = static_cast<std::uint8_t>(r.outcome);
  pair_ops::apply_local(n,1,9,4'000'000,c,{1,false});
  pair_ops::bsm_merge(n,1,t,0,n2,9,5'000'000,.4,{1,false});
  CHECK(resolve({&p,0}).pair == &n2); CHECK(resolve({&p,0}).qubit == 0);
  CHECK(resolve({&t,1}).qubit == 1);
}
TEST_CASE("pair_ops: known three-station storage times give the analytic delivered fidelity") {
  // Hub 9, leaves 10/11. Both one-hop pairs stored at t=0; hub swaps at .01 s;
  // leaves consume at .02 and .03 s. There are no collapses in the oracle state.
  auto p = state(werner(.98),10,9), q = state(werner(.98),9,11); PairState n;
  for (auto* s : {&p,&q}) for (auto& e : s->ep) e.in_memory = true;
  const double t2 = .7;
  const auto r = pair_ops::bsm_merge(p,1,q,0,n,9,10'000'000,.4,{t2,true});
  CHECK(n.ep[0].last_update == 0); CHECK(n.ep[1].last_update == 0);
  LocalOp a; a.measure = true; a.deliver = true; a.u_measure = .3;
  pair_ops::apply_local(n,0,10,20'000'000,a,{t2,true});
  a.correct = true; a.bsm_outcome = static_cast<std::uint8_t>(r.outcome);
  const auto last = pair_ops::apply_local(n,1,11,30'000'000,a,{t2,true});
  REQUIRE(last.finalized);
  const double f = .25 + (.98-.25)*std::exp(-.01/t2);
  const double swap = f*f+(1-f)*(1-f)/3;
  const double expected = .25 + (swap-.25)*std::exp(-(.02+.03)/t2);
  CHECK(pair_ops::observe(n).fidelity == doctest::Approx(expected).epsilon(1e-12));
}
TEST_CASE("serial store: finalized parent trees are observed once, released, and completely reset") {
  SerialPairStore store({0,true});
  auto* p = store.create_pair(0,9,1,.98,0); auto* q = store.create_pair(0,9,2,.98,0);
  LocalOp ac; ac.acquire = true;
  store.apply(0,{p,0},10,0,ac); store.apply(0,{q,1},11,0,ac);
  const int m = store.bsm(0,{p,1},{q,0},9,1,.5,3);
  LocalOp end; end.measure = true; end.deliver = true; end.u_measure = .2;
  store.apply(0,{p,0},10,2,end);
  end.correct = true; end.bsm_outcome = static_cast<std::uint8_t>(m);
  store.apply(0,{q,1},11,3,end);
  CHECK(store.live_pairs() == 0); CHECK(store.released_states() == 3);
  CHECK(store.totals().finalized == 1); CHECK(store.totals().delivered_pairs == 1);
  auto* fresh = store.create_pair(0,42,4,.75,5);
  CHECK(fresh->forward == nullptr); CHECK(fresh->parent[0] == nullptr); CHECK(fresh->parent[1] == nullptr);
  CHECK_FALSE(fresh->naive_read); CHECK_FALSE(fresh->finalized); CHECK(fresh->frame == 0);
  for (const auto& e : fresh->ep) { CHECK(e.owner == 42); CHECK_FALSE(e.retired); CHECK_FALSE(e.in_memory); }
}
#ifndef NDEBUG
TEST_CASE("pair_ops: a non-owner operation aborts in Debug") {
  const pid_t pid = fork(); REQUIRE(pid >= 0);
  if (pid == 0) {
    // Doctest installs a fatal-signal handler; death-test children must not report
    // an expected abort back through the inherited test runner.
    std::signal(SIGABRT, SIG_DFL);
    std::freopen("/dev/null","w",stderr);
    auto p = state(werner(.98)); LocalOp op; op.discard = true;
    pair_ops::apply_local(p,0,999,0,op,{0,false});
    _exit(0);
  }
  int status = 0; REQUIRE(waitpid(pid,&status,0) == pid);
  INFO("child wait status=" << status);
  CHECK(WIFSIGNALED(status)); CHECK(WTERMSIG(status) == SIGABRT);
}
#endif
