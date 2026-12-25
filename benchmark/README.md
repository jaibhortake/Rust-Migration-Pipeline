# Benchmark

Does the pipeline produce correct Rust more often than simpler methods, and can its verdict be trusted?

The results are in [RESULTS.md](RESULTS.md) and on the Benchmark page of the app. `results/` has one line per run, with the Rust that was generated.

## How it is measured

1. **Programs nobody wrote for this benchmark.** 30 real open-source programs and libraries, unmodified (table below).
2. **Held-out tests.** For each program, inputs were generated beforehand and the original's behaviour was recorded: output, exit status, error message.
   They are stored in `heldout/`. No method ever sees them, the pipeline included; it makes its own tests while it runs.
3. **All or nothing.** A program is correct only if every held-out test matches. The share of passed tests is reported too, and so is a
   second score that ignores spaces and line breaks, because a missing blank is a smaller mistake than a wrong result.
4. **The verdict is scored as well.** A *wrong claim* is a result the pipeline called "equivalent" although a held-out test differs.
5. **One part off at a time.** Same programs, same model, same stored replies wherever the prompts are the same.
6. **Repeats** bypass the reply cache, so they show how much the result varies from run to run.

The simple methods get a fair chance: the prompt says that output, exit status and messages must match exactly, and the same crates are allowed.
`py2many` gets a stand-in for the one crate its output needs.

## Limits of this benchmark

- The held-out tests come from the same model as the translations, although from separate calls that ask for adversarial inputs, plus random variations.
  A mistake that the model would never think of testing can be missed by both.
- The programs are small (about 60 to 210 lines), most are well-known algorithms, and the model has probably seen them in training.
- With this few programs the 95% intervals are wide. Read small differences between configurations as "not shown", not as "no effect".
- For C++ there was no other tool to compare with: `c2rust` translates C only.
- Programs were chosen for reading input, being deterministic and ending. One candidate (`text_search`) was dropped before any method had been scored,
  because it never ends on ordinary input,
  and one (`simple_keyword_cypher`) because the model provider's content filter refused it.
- The first run on 24 programs exposed defects that were then fixed, so those 24 are no longer unseen. Six fresh programs were added afterwards;
  RESULTS.md reports them separately.

## Run it

```bash
cd backend
uv run python -m scripts.benchmark run full --jobs 3
uv run python -m scripts.benchmark run oneshot --jobs 3
uv run python -m scripts.benchmark report
```

Finished programs are skipped, so a run can be continued. Set `MAX_CONCURRENT_JOBS` to at least the value of `--jobs`. Results are kept per model, so another
model in `.env` gets its own section in the report. `suite` makes held-out tests for programs you add to `programs/`.

## Programs

| Name | Source | Licence | Lines | Held-out tests | of these error exits | Coverage |
|---|---|---|---|---|---|---|
| `cpp_binary_search_tree` | [TheAlgorithms/C-Plus-Plus/data_structures/binary_search_tree.cpp](https://github.com/TheAlgorithms/C-Plus-Plus/blob/b58abebbdbbdcd632280bd56fca862b0721a0788/data_structures/binary_search_tree.cpp) | MIT | 174 | 30 | 0 | 96% |
| `cpp_chaining` | [TheAlgorithms/C-Plus-Plus/hashing/chaining.cpp](https://github.com/TheAlgorithms/C-Plus-Plus/blob/b58abebbdbbdcd632280bd56fca862b0721a0788/hashing/chaining.cpp) | MIT | 186 | 23 | 0 | 100% |
| `cpp_decimal_to_roman_numeral` | [TheAlgorithms/C-Plus-Plus/others/decimal_to_roman_numeral.cpp](https://github.com/TheAlgorithms/C-Plus-Plus/blob/b58abebbdbbdcd632280bd56fca862b0721a0788/others/decimal_to_roman_numeral.cpp) | MIT | 98 | 30 | 0 | 84% |
| `cpp_gaussian_elimination` | [TheAlgorithms/C-Plus-Plus/numerical_methods/gaussian_elimination.cpp](https://github.com/TheAlgorithms/C-Plus-Plus/blob/b58abebbdbbdcd632280bd56fca862b0721a0788/numerical_methods/gaussian_elimination.cpp) | MIT | 76 | 31 | 1 | 100% |
| `cpp_knapsack` | [TheAlgorithms/C-Plus-Plus/greedy_algorithms/knapsack.cpp](https://github.com/TheAlgorithms/C-Plus-Plus/blob/b58abebbdbbdcd632280bd56fca862b0721a0788/greedy_algorithms/knapsack.cpp) | MIT | 78 | 31 | 1 | 100% |
| `cpp_line_segment_intersection` | [TheAlgorithms/C-Plus-Plus/geometry/line_segment_intersection.cpp](https://github.com/TheAlgorithms/C-Plus-Plus/blob/b58abebbdbbdcd632280bd56fca862b0721a0788/geometry/line_segment_intersection.cpp) | MIT | 104 | 25 | 0 | 95% |
| `cpp_longest_increasing_subsequence` | [TheAlgorithms/C-Plus-Plus/dynamic_programming/longest_increasing_subsequence.cpp](https://github.com/TheAlgorithms/C-Plus-Plus/blob/b58abebbdbbdcd632280bd56fca862b0721a0788/dynamic_programming/longest_increasing_subsequence.cpp) | MIT | 97 | 30 | 0 | 100% |
| `cpp_matrix_exponentiation` | [TheAlgorithms/C-Plus-Plus/others/matrix_exponentiation.cpp](https://github.com/TheAlgorithms/C-Plus-Plus/blob/b58abebbdbbdcd632280bd56fca862b0721a0788/others/matrix_exponentiation.cpp) | MIT | 148 | 30 | 0 | 100% |
| `cpp_merge_sort` | [TheAlgorithms/C-Plus-Plus/sorting/merge_sort.cpp](https://github.com/TheAlgorithms/C-Plus-Plus/blob/b58abebbdbbdcd632280bd56fca862b0721a0788/sorting/merge_sort.cpp) | MIT | 123 | 31 | 1 | 100% |
| `cpp_paranthesis_matching` | [TheAlgorithms/C-Plus-Plus/others/paranthesis_matching.cpp](https://github.com/TheAlgorithms/C-Plus-Plus/blob/b58abebbdbbdcd632280bd56fca862b0721a0788/others/paranthesis_matching.cpp) | MIT | 75 | 14 | 0 | 97% |
| `cpp_segtree` | [TheAlgorithms/C-Plus-Plus/range_queries/segtree.cpp](https://github.com/TheAlgorithms/C-Plus-Plus/blob/b58abebbdbbdcd632280bd56fca862b0721a0788/range_queries/segtree.cpp) | MIT | 219 | 31 | 1 | 99% |
| `cpp_shortest_common_supersequence` | [TheAlgorithms/C-Plus-Plus/dynamic_programming/shortest_common_supersequence.cpp](https://github.com/TheAlgorithms/C-Plus-Plus/blob/b58abebbdbbdcd632280bd56fca862b0721a0788/dynamic_programming/shortest_common_supersequence.cpp) | MIT | 179 | 30 | 0 | 98% |
| `cpp_topological_sort_by_kahns_algo` | [TheAlgorithms/C-Plus-Plus/graph/topological_sort_by_kahns_algo.cpp](https://github.com/TheAlgorithms/C-Plus-Plus/blob/b58abebbdbbdcd632280bd56fca862b0721a0788/graph/topological_sort_by_kahns_algo.cpp) | MIT | 68 | 27 | 0 | 100% |
| `py_autokey` | [TheAlgorithms/Python/ciphers/autokey.py](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/ciphers/autokey.py) | MIT | 151 | 34 | 4 | 100% |
| `py_barcode_validator` | [TheAlgorithms/Python/strings/barcode_validator.py](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/strings/barcode_validator.py) | MIT | 88 | 33 | 3 | 100% |
| `py_burrows_wheeler` | [TheAlgorithms/Python/data_compression/burrows_wheeler.py](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/data_compression/burrows_wheeler.py) | MIT | 177 | 32 | 2 | 82% |
| `py_dijkstra_2` | [TheAlgorithms/Python/graphs/dijkstra_2.py](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/graphs/dijkstra_2.py) | MIT | 126 | 35 | 5 | 100% |
| `py_extended_euclidean_algorithm` | [TheAlgorithms/Python/maths/extended_euclidean_algorithm.py](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/maths/extended_euclidean_algorithm.py) | MIT | 86 | 32 | 2 | 100% |
| `py_infix_to_prefix_conversion` | [TheAlgorithms/Python/data_structures/stacks/infix_to_prefix_conversion.py](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/data_structures/stacks/infix_to_prefix_conversion.py) | MIT | 193 | 33 | 3 | 100% |
| `py_intro_sort` | [TheAlgorithms/Python/sorts/intro_sort.py](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/sorts/intro_sort.py) | MIT | 238 | 32 | 2 | 100% |
| `py_is_ipv6_address_valid` | [TheAlgorithms/Python/maths/is_ipv6_address_valid.py](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/maths/is_ipv6_address_valid.py) | MIT | 127 | 31 | 1 | 100% |
| `py_joint_probability_distribution` | [TheAlgorithms/Python/maths/joint_probability_distribution.py](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/maths/joint_probability_distribution.py) | MIT | 124 | 34 | 4 | 100% |
| `py_merge_insertion_sort` | [TheAlgorithms/Python/sorts/merge_insertion_sort.py](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/sorts/merge_insertion_sort.py) | MIT | 206 | 32 | 2 | 100% |
| `py_minimum_coin_change` | [TheAlgorithms/Python/greedy_methods/minimum_coin_change.py](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/greedy_methods/minimum_coin_change.py) | MIT | 100 | 33 | 3 | 100% |
| `py_postfix_evaluation` | [TheAlgorithms/Python/data_structures/stacks/postfix_evaluation.py](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/data_structures/stacks/postfix_evaluation.py) | MIT | 200 | 38 | 8 | 98% |
| `py_quine_mc_cluskey` | [TheAlgorithms/Python/boolean_algebra/quine_mc_cluskey.py](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/boolean_algebra/quine_mc_cluskey.py) | MIT | 163 | 33 | 3 | 100% |
| `py_sdes` | [TheAlgorithms/Python/other/sdes.py](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/other/sdes.py) | MIT | 96 | 31 | 1 | 100% |
| `py_segment_intersection` | [TheAlgorithms/Python/geometry/segment_intersection.py](https://github.com/TheAlgorithms/Python/blob/9059f70e80e3be3c987b9e7c20d63f5053b0d440/geometry/segment_intersection.py) | MIT | 112 | 34 | 4 | 100% |
| `pylib_roman` | [roman 5.3.post0](https://pypi.org/project/roman/5.3.post0/) | ZPL 2.1 | 166 | 24 | 8 | 97% |
| `pylib_toposort` | [toposort 1.10](https://pypi.org/project/toposort/1.10/) | Apache 2.0 | 95 | 30 | 0 | 100% |

Licence texts are in `licenses/`. The programs are unmodified copies.
