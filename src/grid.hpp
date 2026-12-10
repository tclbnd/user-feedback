#pragma once

#include <vector>

using Grid = std::vector<std::vector<double>>;

class Neighborhood {
public:
    explicit Neighborhood(int n) : n_(n) {}
    std::vector<double> axial(const Grid& field, int x, int y) const;

private:
    int wrap(int i) const { return (i+n_) % n_; }

    int n_;
};
