# Micro-benchmarks (Release builds). Each bench/<name>.cpp becomes the executable <name>.
file(GLOB NOSIG_BENCH_SOURCES CONFIGURE_DEPENDS ${CMAKE_CURRENT_SOURCE_DIR}/*.cpp)
foreach(src ${NOSIG_BENCH_SOURCES})
  get_filename_component(name ${src} NAME_WE)
  add_executable(${name} ${src})
  target_link_libraries(${name} PRIVATE nosig_lib)
endforeach()
