cmake_minimum_required(VERSION 3.16)
project(nosig LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release CACHE STRING "Build type" FORCE)
endif()

option(NOSIG_PROFILE_STATIONS "Disable station inlining for gprof attribution" OFF)
if(NOSIG_PROFILE_STATIONS)
  set_source_files_properties(${CMAKE_SOURCE_DIR}/src/model/station_lp.cpp PROPERTIES COMPILE_OPTIONS "-fno-inline")
endif()
option(NOSIG_TEST_HOOKS "Enable CLI test and benchmark hooks" OFF)
if(NOSIG_TEST_HOOKS)
  add_compile_definitions(NOSIG_TEST_HOOKS)
endif()
option(NOSIG_TSAN "Build with ThreadSanitizer" OFF)
option(NOSIG_NO_INSTR "Disable phase and sampled wait instrumentation" OFF)
option(NOSIG_PAD_QUEUES "Put each per-LP queue header on a separate cache line" ON)
if(NOSIG_NO_INSTR)
  add_compile_definitions(NOSIG_NO_INSTR)
endif()
if(NOSIG_PAD_QUEUES)
  add_compile_definitions(NOSIG_PAD_QUEUES)
endif()
option(NOSIG_NATIVE "Tune for the build machine (-march=native)" ON)

# Release: -O3 -march=native -DNDEBUG. Debug: asserts on (NOSIG_ASSERT_OWNER active).
set(CMAKE_CXX_FLAGS_RELEASE "-O3 -DNDEBUG")
# Zig's C++ driver defines NDEBUG for optimized builds, including -O1. Explicitly
# undo it so Debug/TSan really execute assert() and NOSIG_ASSERT_OWNER.
set(CMAKE_CXX_FLAGS_DEBUG "-O1 -g -UNDEBUG")
set(CMAKE_CXX_FLAGS_RELWITHDEBINFO "-O3 -g -DNDEBUG")

# -ffp-contract=off: every floating-point operation is rounded on its own, so results do not
# depend on where the compiler decides to fuse a multiply-add (inlining, compiler version).
set(NOSIG_COMMON_FLAGS -Wall -Wextra -Wpedantic -ffp-contract=off)
if(NOSIG_NATIVE)
  list(APPEND NOSIG_COMMON_FLAGS -march=native)
endif()
if(NOSIG_TSAN)
  list(APPEND NOSIG_COMMON_FLAGS -fsanitize=thread -fno-omit-frame-pointer)
  add_link_options(-fsanitize=thread)
endif()
add_compile_options(${NOSIG_COMMON_FLAGS})

find_package(Threads REQUIRED)

# ---- build info (compiler, flags) and git info (refreshed at every build) ----
string(TOUPPER "${CMAKE_BUILD_TYPE}" NOSIG_BT_UPPER)
string(REPLACE ";" " " NOSIG_COMMON_FLAGS_STR "${NOSIG_COMMON_FLAGS}")
set(NOSIG_COMPILER_FLAGS
    "${CMAKE_CXX_FLAGS} ${CMAKE_CXX_FLAGS_${NOSIG_BT_UPPER}} ${NOSIG_COMMON_FLAGS_STR} -std=c++20")
string(STRIP "${NOSIG_COMPILER_FLAGS}" NOSIG_COMPILER_FLAGS)
string(REGEX REPLACE "  +" " " NOSIG_COMPILER_FLAGS "${NOSIG_COMPILER_FLAGS}")
if(NOSIG_TSAN)
  set(NOSIG_TSAN_BOOL "true")
else()
  set(NOSIG_TSAN_BOOL "false")
endif()
set(NOSIG_GEN_DIR ${CMAKE_BINARY_DIR}/generated)
file(MAKE_DIRECTORY ${NOSIG_GEN_DIR})
configure_file(src/core/build_info.cpp.in ${NOSIG_GEN_DIR}/build_info.cpp @ONLY)

# The git hash is refreshed at every build (not only at configure time), so a result line can
# never carry a stale hash. The file is rewritten only when the hash or dirty flag changes.
add_custom_target(nosig_git_info ALL
  COMMAND ${CMAKE_COMMAND}
          -DSRC_DIR=${CMAKE_SOURCE_DIR}
          -DOUT=${NOSIG_GEN_DIR}/git_info.cpp
          -P ${CMAKE_SOURCE_DIR}/cmake/git_info.cmake
  BYPRODUCTS ${NOSIG_GEN_DIR}/git_info.cpp
  COMMENT "Refreshing git info"
  VERBATIM)

# ---- library: everything under src/ except main.cpp ----
file(GLOB_RECURSE NOSIG_LIB_SOURCES CONFIGURE_DEPENDS ${CMAKE_SOURCE_DIR}/src/*.cpp)
list(FILTER NOSIG_LIB_SOURCES EXCLUDE REGEX "/src/main\\.cpp$")
add_library(nosig_lib STATIC
  ${NOSIG_LIB_SOURCES}
  ${NOSIG_GEN_DIR}/build_info.cpp
  ${NOSIG_GEN_DIR}/git_info.cpp)
add_dependencies(nosig_lib nosig_git_info)
target_include_directories(nosig_lib PUBLIC ${CMAKE_SOURCE_DIR}/src)
target_include_directories(nosig_lib SYSTEM PUBLIC ${CMAKE_SOURCE_DIR}/third_party)
target_link_libraries(nosig_lib PUBLIC Threads::Threads)

add_executable(nosig src/main.cpp)
target_link_libraries(nosig PRIVATE nosig_lib)

add_subdirectory(tools)
add_subdirectory(bench)

enable_testing()
add_subdirectory(tests)
