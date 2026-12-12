# All tests/*.cpp are compiled into one doctest binary. Adding a test file needs no edit here.
file(GLOB NOSIG_TEST_SOURCES CONFIGURE_DEPENDS ${CMAKE_CURRENT_SOURCE_DIR}/*.cpp)
add_executable(nosig_tests ${NOSIG_TEST_SOURCES})
target_link_libraries(nosig_tests PRIVATE nosig_lib)
# doctest uses __COUNTER__, which newer clang reports under -Wpedantic.
include(CheckCXXCompilerFlag)
check_cxx_compiler_flag(-Wc2y-extensions NOSIG_HAS_WC2Y)
if(NOSIG_HAS_WC2Y)
  target_compile_options(nosig_tests PRIVATE -Wno-c2y-extensions)
endif()
target_compile_definitions(nosig_tests PRIVATE NOSIG_SOURCE_DIR="${CMAKE_SOURCE_DIR}")

add_test(NAME unit COMMAND nosig_tests)
set_tests_properties(unit PROPERTIES TIMEOUT 1800)

# The P0 acceptance command: the binary runs end to end and appends one result line.
add_test(NAME cli_smoke
         COMMAND nosig --config ${CMAKE_SOURCE_DIR}/configs/S_direct.json --engine serial
                 --store serial --threads 1 --seed 1 --out ${CMAKE_BINARY_DIR}/smoke.jsonl)

add_test(NAME p4_tools COMMAND python3 ${CMAKE_CURRENT_SOURCE_DIR}/test_p4_tools.py ${CMAKE_BINARY_DIR})
