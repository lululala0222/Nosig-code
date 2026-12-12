#pragma once
#include <cstdio>
#include <fstream>
#include <stdexcept>
#include <string>
#include <vector>
namespace nosig::analysis {
inline std::string shell_quote(const std::string& s) {
  std::string q = "'";
  for (char c : s) q += c == '\'' ? "'\\''" : std::string(1,c);
  return q + "'";
}
// Gzip is used on both trace-writing and reading sides; no extra C++ dependencies.
class GzipCsv {
 public:
  explicit GzipCsv(const std::string& path) {
    if (!std::ifstream(path)) throw std::runtime_error("cannot open " + path);
    file_ = popen(("gzip -dc -- " + shell_quote(path)).c_str(),"r");
    if (!file_) throw std::runtime_error("cannot decompress " + path);
    if (!next()) throw std::runtime_error("missing trace CSV header");
  }
  ~GzipCsv() { if (file_) pclose(file_); }
  GzipCsv(const GzipCsv&) = delete;
  bool next() {
    if (!file_) return false;
    char line[1024];
    if (!std::fgets(line,sizeof line,file_)) {
      if (std::ferror(file_)) throw std::runtime_error("trace read failed");
      const int status = pclose(file_); file_ = nullptr;
      if (status) throw std::runtime_error("trace gzip failed");
      fields.clear(); return false;
    }
    std::string row(line);
    if (row.back() != '\n') throw std::runtime_error("trace row too long or truncated");
    row.pop_back(); fields.clear();
    std::size_t begin = 0;
    do {
      const auto end = row.find(',',begin);
      fields.push_back(row.substr(begin,end == std::string::npos ? end : end-begin));
      if (end == std::string::npos) break;
      begin = end+1;
    } while (true);
    return true;
  }
  std::vector<std::string> fields;
 private:
  FILE* file_ = nullptr;
};
} // namespace nosig::analysis
