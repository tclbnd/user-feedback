#include "grid.hpp"

std::vector<double> Neighborhood::axial(const Grid& field, int x, int y) const {
    // The sample list follows the east, west, north, south order used by the flow.
    const std::vector<int> columns = {wrap(x+1), wrap(x-1), x, x};
    const std::vector<int> rows = {y, y, wrap(y+1), wrap(y-1)};
    std::vector<double> values;
    for (std::size_t point = 0; point < rows.size(); ++point)
        values.push_back(field[rows[point]][columns[point]]);
    return values;
}
