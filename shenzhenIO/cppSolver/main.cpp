#include "solver_api.h"

#include <fstream>
#include <iostream>
#include <sstream>

int main(int argc, char* argv[]) {
    if (argc != 1 && argc != 3) {
        std::cerr << "Usage: cppSolver [input.txt output.txt]\n";
        return 2;
    }

    const char* input_path = argc == 3 ? argv[1] : "../input.txt";
    const char* output_path = argc == 3 ? argv[2] : "../output.txt";
    std::ifstream input(input_path);
    if (!input) {
        std::cerr << "Cannot open input: " << input_path << '\n';
        return 2;
    }
    std::ostringstream board;
    board << input.rdbuf();

    ShenzhenResult result{};
    const int status = shenzhen_solve(board.str().c_str(), 0, nullptr, nullptr, &result);
    if (status != SHENZHEN_SOLVED && status != SHENZHEN_NO_SOLUTION) {
        std::cerr << (result.text ? result.text : "Solver failed.") << '\n';
        shenzhen_free(result.text);
        return 2;
    }

    std::ofstream output(output_path);
    output << result.text;
    shenzhen_free(result.text);
    if (!output) {
        std::cerr << "Cannot write output: " << output_path << '\n';
        return 2;
    }
    std::cout << "Search time: " << result.elapsed_ms << " ms\n";
    return 0;
}
