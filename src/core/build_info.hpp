// Facts about the build that every result line records.
#pragma once

namespace nosig {
extern const char* const kGitHash;        // refreshed at every build (cmake/git_info.cmake)
extern const bool kGitDirty;              // uncommitted changes in code that goes into the binary
extern const char* const kCompiler;       // e.g. "GNU 13.3.0"
extern const char* const kCompilerFlags;  // e.g. "-O3 -DNDEBUG -Wall ... -march=native -std=c++20"
extern const char* const kBuildType;      // Release, Debug, ...
extern const bool kTsan;
}  // namespace nosig
