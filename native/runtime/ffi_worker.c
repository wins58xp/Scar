
// ---- runtime of the process-isolated FFI worker ----
// (SCAR_BLOCKING_PINNED: the caller holds the worker's mutex, so
// the task cannot move to another thread midway; see scar_move_off_zero)
static int scar_ffi_write_exact(int fd, const void *buf, size_t n) {
    size_t sent = 0;
    while (sent < n) {
        ssize_t w = SCAR_BLOCKING_PINNED(write(fd, (const char *)buf + sent, n - sent));
        if (w <= 0) return 0;
        sent += (size_t)w;
    }
    return 1;
}
static int scar_ffi_read_exact(int fd, void *buf, size_t n) {
    size_t got = 0;
    while (got < n) {
        ssize_t r = SCAR_BLOCKING_PINNED(read(fd, (char *)buf + got, n - got));
        if (r <= 0) return 0;
        got += (size_t)r;
    }
    return 1;
}
static int scar_ffi_write_i32(int fd, int32_t v)  { return scar_ffi_write_exact(fd, &v, 4); }
static int scar_ffi_write_i64(int fd, int64_t v)  { return scar_ffi_write_exact(fd, &v, 8); }
static int scar_ffi_write_f64(int fd, double v)   { return scar_ffi_write_exact(fd, &v, 8); }
static int scar_ffi_write_f32(int fd, float v)    { return scar_ffi_write_exact(fd, &v, 4); }
static int scar_ffi_write_u8(int fd, uint8_t v)   { return scar_ffi_write_exact(fd, &v, 1); }
static int scar_ffi_write_u32(int fd, uint32_t v) { return scar_ffi_write_exact(fd, &v, 4); }
static int scar_ffi_write_u64(int fd, uint64_t v) { return scar_ffi_write_exact(fd, &v, 8); }
static int scar_ffi_write_i16(int fd, int16_t v) { return scar_ffi_write_exact(fd, &v, 2); }
static int scar_ffi_write_bool(int fd, uint8_t v) { return scar_ffi_write_exact(fd, &v, 1); }
static int scar_ffi_write_ptr(int fd, uint64_t v) { return scar_ffi_write_exact(fd, &v, 8); }
static int scar_ffi_write_str(int fd, const char *s) {
    // No is_null flag: unlike scar_ffi_read_str() (which reads
    // a RETURN VALUE from C, where NULL is a real result,
    // different from ""), this function only writes str ARGUMENTS to
    // the worker -- SCAR's `str` type is not nullable (that is
    // Option<T>/Result<T>, another mechanism), so there is never a NULL
    // to encode here. It has to match byte for byte the
    // worker's read_str() (ffi_worker.py, build_worker_source),
    // which reads length+bytes directly without any flag -- and the same
    // approach FfiWorkerPool.call() already uses on the Python side
    // (ffi_worker.py) when sending str arguments to that same worker.
    // Before this fix, the extra flag desynchronized the framing of the
    // pipe with the first str the compiled binary sent: the
    // worker took the flag byte as the first byte of a
    // 4-byte length, asked for too much and stayed blocked
    // forever in its read() -- a real deadlock, not of the
    // tasks/Chan<T> mechanism but of the isolated FFI pipe's framing.
    uint32_t len = (uint32_t)strlen(s);
    if (!scar_ffi_write_exact(fd, &len, 4)) return 0;
    if (len > 0 && !scar_ffi_write_exact(fd, s, len)) return 0;
    return 1;
}
static int scar_ffi_read_i32(int fd, int32_t *out)  { return scar_ffi_read_exact(fd, out, 4); }
static int scar_ffi_read_i64(int fd, int64_t *out)  { return scar_ffi_read_exact(fd, out, 8); }
static int scar_ffi_read_f64(int fd, double *out)  { return scar_ffi_read_exact(fd, out, 8); }
static int scar_ffi_read_f32(int fd, float *out)   { return scar_ffi_read_exact(fd, out, 4); }
static int scar_ffi_read_u8(int fd, uint8_t *out)  { return scar_ffi_read_exact(fd, out, 1); }
static int scar_ffi_read_u32(int fd, uint32_t *out) { return scar_ffi_read_exact(fd, out, 4); }
static int scar_ffi_read_u64(int fd, uint64_t *out) { return scar_ffi_read_exact(fd, out, 8); }
static int scar_ffi_read_i16(int fd, int16_t *out) { return scar_ffi_read_exact(fd, out, 2); }
static int scar_ffi_read_bool(int fd, uint8_t *out) { return scar_ffi_read_exact(fd, out, 1); }
static int scar_ffi_read_ptr(int fd, uint64_t *out) { return scar_ffi_read_exact(fd, out, 8); }
static int scar_ffi_read_str(int fd, char **out, uint8_t *is_null) {
    if (!scar_ffi_read_exact(fd, is_null, 1)) return 0;
    if (*is_null) { *out = NULL; return 1; }
    uint32_t len;
    if (!scar_ffi_read_exact(fd, &len, 4)) return 0;
    char *s = scar_malloc((size_t)len + 1);
    if (len > 0 && !scar_ffi_read_exact(fd, s, len)) return 0;
    s[len] = 0;
    *out = s;
    return 1;
}

typedef struct {
    int wfd;
    int rfd;
    pid_t pid;
    volatile sig_atomic_t dead;
    char dead_reason[160];
@@MUTEX_FIELD@@} ScarFfiWorkerHandle;

static int scar_ffi_strict_mode(void) {
    const char *v = getenv("SCAR_FFI_STRICT");
    return v != NULL && v[0] != '\0' && strcmp(v, "0") != 0;
}

// Cause of death of the worker -- reaps it with waitpid() (a dead worker is never
// restarted, same policy as
// FfiWorkerPool in ffi_worker.py: a live handle on the
// SCAR program's side that in fact no longer exists anywhere would be
// the same kind of silent inconsistent state all this
// replaces, only one level up).
static const char *scar_ffi_worker_crash_reason(pid_t pid) {
    static char buf[128];
    int status;
    if (pid <= 0 || waitpid(pid, &status, 0) < 0) {
        snprintf(buf, sizeof(buf), SCAR_TR("the exact cause could not be determined", "no se pudo determinar la causa exacta"));
        return buf;
    }
    if (WIFSIGNALED(status)) {
        int sig = WTERMSIG(status);
        const char *nm = strsignal(sig);
        snprintf(buf, sizeof(buf), SCAR_TR("ended by %s", "termino por %s"), nm ? nm : SCAR_TR("an unknown signal", "una señal desconocida"));
    } else if (WIFEXITED(status)) {
        snprintf(buf, sizeof(buf), SCAR_TR("ended with exit code %d", "terminó con código de salida %d"), WEXITSTATUS(status));
    } else {
        snprintf(buf, sizeof(buf), SCAR_TR("ended unexpectedly", "termino de forma inesperada"));
    }
    return buf;
}

static void scar_ffi_worker_mark_dead(ScarFfiWorkerHandle *h, const char *reason) {
    h->dead = 1;
    strncpy(h->dead_reason, reason, sizeof(h->dead_reason) - 1);
    h->dead_reason[sizeof(h->dead_reason) - 1] = 0;
    if (h->pid > 0) kill(h->pid, SIGKILL);  // no-op if it already died
}

static void scar_ffi_worker_start_one(ScarFfiWorkerHandle *h, const char *libname, const char *path, int strict) {
    const char *fail_reason = NULL;
    int inpipe[2];
    int outpipe[2];
    if (pipe(inpipe) != 0 || pipe(outpipe) != 0) {
        fail_reason = SCAR_TR("could not create the pipe for the worker", "no se pudo crear el pipe para el worker");
    } else {
        pid_t pid = fork();
        if (pid < 0) {
            close(inpipe[0]); close(inpipe[1]); close(outpipe[0]); close(outpipe[1]);
            fail_reason = SCAR_TR("fork() failed when launching the worker", "fork() fallo al lanzar el worker");
        } else if (pid == 0) {
            // child: still single-threaded (this runs BEFORE any
            // SCAR spawn, see the start of main() below) -- exec()
            // is safe, without the risk of fork() with live threads.
            dup2(inpipe[0], 0);
            dup2(outpipe[1], 1);
            close(inpipe[0]); close(inpipe[1]);
            close(outpipe[0]); close(outpipe[1]);
            execl(path, path, (char *)NULL);
            _exit(127);  // execl() failed -- the parent sees it as a broken pipe
        } else {
            close(inpipe[0]);
            close(outpipe[1]);
            h->wfd = inpipe[1];
            h->rfd = outpipe[0];
            h->pid = pid;
            h->dead = 0;
        }
    }
    if (fail_reason == NULL) return;
    strncpy(h->dead_reason, fail_reason, sizeof(h->dead_reason) - 1);
    h->dead_reason[sizeof(h->dead_reason) - 1] = 0;
    h->dead = 1;
    if (strict) {
        fflush(stdout);
        fprintf(stderr,
            SCAR_TR("[scar] safe mode (SCAR_FFI_STRICT): could not start the isolated FFI "
            "worker for '%s' (%s) -- loading is refused instead of "
            "running its extern calls without process isolation\n", "[scar] modo seguro (SCAR_FFI_STRICT): no se pudo iniciar el worker "
            "FFI aislado para '%s' (%s) -- se rechaza la carga en vez de "
            "ejecutar sus llamadas extern sin aislamiento de proceso\n"),
            libname, fail_reason);
        fflush(stderr);
        exit(1);
    }
    fprintf(stderr,
        SCAR_TR("[scar] warning: could not start the isolated FFI worker for '%s' "
        "(%s) -- unlike the interpreter, this already compiled binary has "
        "no mode without isolation to fall back to: its extern calls will "
        "panic as soon as they are used in this run. Run with "
        "SCAR_FFI_STRICT=1 to refuse this from the start instead of failing "
        "only at the first use.\n", "[scar] aviso: no se pudo iniciar el worker FFI aislado para '%s' "
        "(%s) -- a diferencia del interprete, este binario ya compilado no "
        "tiene un modo sin aislamiento al que caer: sus llamadas extern van "
        "a panickear apenas se las use en esta corrida. Corre con "
        "SCAR_FFI_STRICT=1 para rechazar esto de entrada en vez de fallar "
        "recien en el primer uso.\n"),
        libname, fail_reason);
}

