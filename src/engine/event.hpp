// Events: small POD structs, stored by value in heaps and outboxes (no allocation per event).
#pragma once

#include <cstdint>
#include <type_traits>

#include "core/types.hpp"

namespace nosig {

struct PairState;

enum class EventType : std::uint16_t {
  ContactStep = 0,   // satellite, self: new contact-plan step, re-pick the station pairs
  Emit,              // satellite, self: one coincidence on one of its station pairs
  PhotonArrival,     // satellite -> station: one half of a pair arrives (ownership transfer)
  Cutoff,            // station, self: cutoff timer of a memory slot
  SwapResult,        // hub -> leaf: classical BSM result over fiber
  kCount
};

inline constexpr std::uint8_t kSwapOutcomeMask = 0x03;
inline constexpr std::uint8_t kSwapSuccess = 0x04;
inline constexpr std::uint8_t kSwapCorrects = 0x08;

inline constexpr int kNumEventTypes = static_cast<int>(EventType::kCount);
const char* to_string(EventType t);

// Total order of events: (time, src, seq). `seq` is a counter of the sending LP, so the order
// is a function of the model alone and is the same in every engine.
struct Event {
  sim_time_t time;       // when the destination handles it
  std::uint64_t seq;     // per-source sequence number
  lp_id_t src;
  lp_id_t dst;
  EventType type;
  std::uint8_t qubit;    // PhotonArrival: which qubit of the pair travels
  std::uint8_t flags;    // SwapResult: bit0-1 BSM outcome, bit2 success, bit3 recipient corrects
  std::uint32_t a;       // ContactStep: step; Emit: chain slot; Cutoff: memory slot;
                         // PhotonArrival: partner station (LP id)
  PairState* pair;       // PhotonArrival: the pair whose qubit travels
  std::uint64_t b;       // Emit: step generation; Cutoff: slot generation;
                         // SwapResult: uid of the recipient's 1-hop pair;
                         // PhotonArrival: original 1-hop uid (never read through a forwarded pointer)
};
static_assert(std::is_trivially_copyable_v<Event>);
static_assert(sizeof(Event) == 48);

inline bool event_before(const Event& x, const Event& y) {
  if (x.time != y.time) return x.time < y.time;
  if (x.src != y.src) return x.src < y.src;
  return x.seq < y.seq;
}

}  // namespace nosig
