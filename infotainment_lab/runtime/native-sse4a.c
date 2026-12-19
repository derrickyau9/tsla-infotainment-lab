/* INFOZ Chromium uses AMD SSE4a even in its ordinary x86-64 renderer.
 * Emulate immediate INSERTQ/EXTRQ in the main executable on other CPUs.
 * Only the saved low XMM word and instruction pointer change. */
#define _GNU_SOURCE
#include <cpuid.h>
#include <link.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <string.h>
#include <ucontext.h>

static uintptr_t text_start, text_end;

static int executable(struct dl_phdr_info *image, size_t size, void *data) {
    (void)size;
    (void)data;
    for (int i = 0; i < image->dlpi_phnum; ++i) {
        const ElfW(Phdr) *p = &image->dlpi_phdr[i];
        if (p->p_type == PT_LOAD && (p->p_flags & (PF_R | PF_X)) == (PF_R | PF_X)) {
            text_start = image->dlpi_addr + p->p_vaddr;
            text_end = text_start + p->p_memsz;
            break;
        }
    }
    return 1;  /* First object only. Do not interpret JIT or shared library code. */
}

static int emulate(mcontext_t *context) {
    uintptr_t ip = context->gregs[REG_RIP];
    if (!context->fpregs || ip < text_start || ip >= text_end || text_end - ip < 6)
        return 0;
    const uint8_t *code = (const uint8_t *)ip;
    int insert = code[0] == 0xf2;
    if (!insert && code[0] != 0x66) return 0;
    unsigned rex = (code[1] & 0xf0) == 0x40 ? code[1] : 0;
    if (rex && text_end - ip < 7) return 0;
    const uint8_t *op = code + 1 + !!rex;
    if (op[0] != 0x0f || op[1] != 0x78 || (op[2] & 0xc0) != 0xc0) return 0;
    unsigned reg = ((op[2] >> 3) & 7) | ((rex & 4) << 1);
    unsigned rm = (op[2] & 7) | ((rex & 1) << 3);
    if (!insert && reg != 0) return 0;
    unsigned length = op[3] & 63, index = op[4] & 63;
    if (!length) length = 64;
    if (length + index > 64) return 0;
    uint64_t mask = UINT64_MAX >> (64 - length);
    struct _libc_xmmreg *xmm = context->fpregs->_xmm;
    unsigned dest = insert ? reg : rm;
    uint64_t source, result;
    memcpy(&source, &xmm[rm], sizeof(source));
    if (insert) {
        memcpy(&result, &xmm[dest], sizeof(result));
        result = (result & ~(mask << index)) | ((source & mask) << index);
    } else {
        result = (source >> index) & mask;
    }
    memcpy(&xmm[dest], &result, sizeof(result));
    context->gregs[REG_RIP] += 6 + !!rex;
    return 1;
}

static void invalid_instruction(int sig, siginfo_t *info, void *ctx) {
    if (info->si_code == ILL_ILLOPN && emulate(&((ucontext_t *)ctx)->uc_mcontext))
        return;
    struct sigaction action = {.sa_handler = SIG_DFL};
    sigaction(sig, &action, NULL);
    raise(sig);
}

static void install(void) {
    struct sigaction current;
    if (sigaction(SIGILL, NULL, &current) || current.sa_handler != SIG_DFL) return;
    struct sigaction action = {.sa_sigaction = invalid_instruction,
                               .sa_flags = SA_SIGINFO | SA_ONSTACK};
    sigaction(SIGILL, &action, NULL);
}

__attribute__((constructor)) static void init(void) {
    unsigned a, b, c, d;
    if (__get_cpuid(0x80000001, &a, &b, &c, &d) && (c & bit_SSE4a)) return;
    dl_iterate_phdr(executable, NULL);
    if (!text_start) return;
    install();
    /* Chromium resets signal dispositions during zygote startup. */
    pthread_atfork(NULL, NULL, install);
}
