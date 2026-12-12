# One executable per tool. Add new tools here (nosig-contacts, strict_bound, ...).
add_executable(nosig-snapshot snapshot.cpp)
target_link_libraries(nosig-snapshot PRIVATE nosig_lib)
set_target_properties(nosig-snapshot PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}")

add_executable(nosig-contacts contacts.cpp)
target_link_libraries(nosig-contacts PRIVATE nosig_lib)
set_target_properties(nosig-contacts PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}")

add_executable(strict_bound strict_bound.cpp)
target_link_libraries(strict_bound PRIVATE nosig_lib)
set_target_properties(strict_bound PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}")

add_executable(imbalance imbalance.cpp)
target_link_libraries(imbalance PRIVATE nosig_lib)
set_target_properties(imbalance PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}")
