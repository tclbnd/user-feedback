#include "lsm.hpp"

#include <array>
#include <cstdlib>
#include <filesystem>
#include <iostream>
#include <stdexcept>
#include <unistd.h>

namespace {

namespace fs = std::filesystem;
using lsm::Store;

class Directory {
public:
    Directory() {
        std::string pattern = (fs::temp_directory_path() / "lsm-native-XXXXXX").string();
        const auto path = ::mkdtemp(pattern.data());
        if (!path) throw std::runtime_error("cannot create working directory");
        path_ = path;
    }
    ~Directory() {
        std::error_code ignored;
        fs::remove_all(path_, ignored);
    }
    const fs::path& path() const { return path_; }

private:
    fs::path path_;
};

void require(bool result) {
    if (!result) throw std::runtime_error("unexpected store state");
}

void journal() {
    Directory tmp;
    const std::string binary("a\0b", 3);
    {
        Store db(tmp.path());
        db.commit({{"a", "one"}, {"b", binary}, {"a", "two"}, {"empty", ""}});
        require(db.get("a") == "two");
        require(db.get("b") == binary);
        require(db.get("empty") == "");
    }
    {
        Store db(tmp.path());
        require(db.get("a") == "two");
        require(db.get("b") == binary);
        require(db.stats().sequence == 4);
        db.flush();
        db.wait();
    }
    Store db(tmp.path());
    require(db.get("empty") == "");
    require(db.stats().sequence == 4);
}

void snapshots() {
    Directory tmp;
    Store db(tmp.path());
    const auto empty = db.snapshot();
    db.commit({{"item", "old"}});
    const auto old = db.snapshot();
    db.commit({{"item", std::nullopt}});
    require(!db.get("item"));
    require(!db.get("item", &empty));
    require(db.get("item", &old) == "old");
}

void tables() {
    Directory tmp;
    {
        Store db(tmp.path());
        db.commit({{"b", "two"}, {"a", "one"}});
        db.flush();
        db.wait();
        require(db.get("a") == "one");
        db.commit({{"b", std::nullopt}, {"c", "three"}});
        db.flush();
        db.wait();
        require(!db.get("b") && db.get("c") == "three");
    }
    Store db(tmp.path());
    require(!db.get("b") && db.get("a") == "one" && db.get("c") == "three");
}

}  // namespace

int main() {
    try {
        const std::array tests{journal, snapshots, tables};
        for (const auto test : tests) test();
        std::cout << "tests passed: " << tests.size() << '\n';
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
