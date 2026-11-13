"""Upstream VerilogEval result classification, used only after simulation.

Source: NVlabs/verilog-eval, scripts/sv-iv-analyze.
Revision: c498220d0a52248f8e3fdffe279075215bde2da6.
SPDX-FileCopyrightText: Copyright (c) 2024 NVIDIA CORPORATION & AFFILIATES.
SPDX-License-Identifier: MIT
The ResultRecord and analyze_result definitions are retained verbatim.

MIT License

Copyright (c) 2023-2024 NVIDIA Research Projects

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.


This project contains code from human-eval (https://github.com/openai/human-eval/).

The MIT License

Copyright (c) OpenAI (https://openai.com)

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.


"""
from dataclasses import dataclass
import re

@dataclass
class ResultRecord:
  passfail      : str    = '?'
  num_mismatch  : int    = 0
  prompt_tokens : int    = 0
  resp_tokens   : int    = 0
  cost          : float  = 0.0


def analyze_result( results, problem, sample, generate_log, compile_log, verilog ):

  # record to store result information

  result_record = ResultRecord()

  # process generate log

  prompt_tokens_pattern = r"prompt_tokens\s*=\s*(\d+)"
  resp_tokens_pattern   = r"resp_tokens\s*=\s*(\d+)"
  cost_pattern          = r"cost\s*=\s*(\d+.\d+)"

  with open( generate_log, 'r' ) as file:
    for line in file:

      match = re.search(prompt_tokens_pattern,line)
      if match:
        result_record.prompt_tokens = int(match.group(1))

      match = re.search(resp_tokens_pattern,line)
      if match:
        result_record.resp_tokens = int(match.group(1))

      match = re.search(cost_pattern,line)
      if match:
        result_record.cost = float(match.group(1))

  # process compile log

  result_record.passfail = '?'
  with open( compile_log, 'r' ) as file:

    error_C     = False
    error_p     = False
    no_mismatch = False

    mismatch_pattern = r'^Mismatches: (\d+) in \d+ samples$'

    for line in file:

      if "syntax error" in line:
        result_record.passfail = 'S'
        break

      if "error" in line:
        error_C = True

      if "error: This assignment requires an explicit cast" in line:
        result_record.passfail = 'e'
        break

      if "error: Sized numeric constant must have a size greater than zero" in line:
        result_record.passfail = '0'
        break

      if "warning: always_comb process has no sensitivities" in line:
        result_record.passfail = 'n'
        break

      if "found no sensitivities so it will never trigger" in line:
        result_record.passfail = 'n'
        break

      if "is declared here as wire" in line:
        result_record.passfail = 'w'
        break

      if "Unknown module type" in line:
        result_record.passfail = 'm'
        break

      if "Unable to bind wire/reg" in line:
        error_p = True

      if "Unable to bind wire/reg/memory `clk'" in line:
        result_record.passfail = 'c'
        break

      if "TIMEOUT" in line:
        result_record.passfail = 'T'
        break

      match = re.match( mismatch_pattern, line )
      if match:
        num_mismatch = int(match.group(1))
        if num_mismatch == 0:
          no_mismatch = True
        else:
          result_record.num_mismatch = num_mismatch

    if result_record.passfail == '?' and error_p:
      result_record.passfail = 'p'

    if result_record.passfail == '?' and error_C:
      result_record.passfail = 'C'

    if result_record.passfail == '?' and no_mismatch:
      result_record.passfail = '.'

  # process verilog to identify possible runtime issues

  if result_record.passfail == '?':

    with open( verilog, 'r' ) as file:

      for line in file:

        if "posedge reset" in line:
          result_record.passfail = 'r'
          break

        if "negedge reset" in line:
          result_record.passfail = 'r'
          break

        if "posedge r)" in line:
          result_record.passfail = 'r'
          break

      if result_record.passfail == '?':
        result_record.passfail = 'R'

  results.add_result( problem, sample, result_record )

