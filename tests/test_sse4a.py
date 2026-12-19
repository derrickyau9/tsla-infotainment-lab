import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(sys.platform == 'linux' and platform.machine() == 'x86_64',
                     'SSE4a compatibility requires Linux x86_64')
@unittest.skipUnless(shutil.which('gcc'), 'requires gcc')
class TestSSE4a(unittest.TestCase):
    def test_immediate_insertq_and_extrq(self):
        source = Path(__file__).resolve().parents[1] / 'infotainment_lab/runtime/native-sse4a.c'
        with tempfile.TemporaryDirectory() as work:
            subprocess.run(['gcc', '-shared', '-fPIC', '-O2', str(source), '-o', 'sse4a.so'],
                           cwd=work, check=True)
            subprocess.run(['gcc', '-O2', '-msse4a', '-x', 'c', '-', '-o', 'probe'],
                           cwd=work, check=True, text=True, input=r'''
#include <assert.h>
#include <stdint.h>
#include <x86intrin.h>

int main(void) {
    /* Keep both operands unknown at compile time. */
    volatile uint64_t dst = UINT64_C(0x0123456789abcdef);
    volatile uint64_t src = UINT64_C(0x76543210fedcba98);
    __m128i a = _mm_cvtsi64_si128(dst), b = _mm_cvtsi64_si128(src);
    assert(_mm_cvtsi128_si64(_mm_inserti_si64(a, b, 16, 8)) == 0x0123456789ba98ef);
    assert(_mm_cvtsi128_si64(_mm_extracti_si64(a, 16, 8)) == 0xabcd);
    assert(_mm_cvtsi128_si64(_mm_inserti_si64(a, b, 8, 8)) == 0x0123456789ab98ef);
    assert(_mm_cvtsi128_si64(_mm_extracti_si64(a, 8, 8)) == 0xcd);
    return 0;
}
''')
            subprocess.run(['./probe'], cwd=work, check=True, timeout=10,
                           env=dict(os.environ, LD_PRELOAD='./sse4a.so'))
