#include "engine/event.hpp"

namespace nosig {

const char* to_string(EventType t) {
  switch (t) {
    case EventType::ContactStep: return "contact_step";
    case EventType::Emit: return "emit";
    case EventType::PhotonArrival: return "photon_arrival";
    case EventType::Cutoff: return "cutoff";
    case EventType::SwapResult: return "swap_result";
    case EventType::kCount: break;
  }
  return "?";
}

}  // namespace nosig
