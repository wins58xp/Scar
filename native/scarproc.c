// native/scarproc.c -- start a program and check whether it ended, without SDL (lib/editor and the IDE).
//
//   scar_proc_spawn(args, output, folder, append) -> pid
//        runs a program in the background, WITHOUT a shell: `args` are the program and its arguments separated
//        by the character 0x1f (unit separator: it does not appear in a path or in a normal
//        argument), and it is launched directly with execvp. What it writes (output and errors) goes to the file
//        `output` (with append != 0 it is added at the end; otherwise, it is replaced). With a non-empty `folder`,
//        the program runs in that folder. -1 if it could not.
//   scar_proc_state(pid) -> i32             -1 still running; if it ended, its exit code
//                                            (128 + signal if it was killed). Reaps the process: asking
//                                            again after it ended gives -2.
//   scar_proc_matar(pid) -> i32              sends SIGTERM to its whole group (and SIGKILL if it does not give in).
//   scar_proc_esperar(pid, ms) -> i32        waits up to `ms` milliseconds for it to end.
//   scar_proc_newest(a, b) -> i32         1 if file `a` exists and is newer than `b`.
//
// No shell in between (no `sh -c command` built as text, where a badly quoted file name
// could sneak in another command): each argument reaches the program as is, whatever its
// content.
//
// The launched program gets no input (stdin is /dev/null) and lives in its own process
// group, so killing it also kills whatever it launched (compiler -> binary).
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

/* Language of the messages (SCAR's i18n.py): SCAR_LANG=es or =en when running;
   if it is not set, SCAR_LANG_DEFAULT_ES, which build_natives.py sets the same as
   i18n.DEFAULT. It is read once. */
#ifndef SCAR_LANG_DEFAULT_ES
#define SCAR_LANG_DEFAULT_ES 0  /* same as i18n.DEFAULT (checked by scripts/test_runtime_c.py) */
#endif
static int scarlib_lang_cache = -1;
static int scarlib_lang_es(void) {
    int v = __atomic_load_n(&scarlib_lang_cache, __ATOMIC_RELAXED);
    if (v < 0) {
        const char *l = getenv("SCAR_LANG");
        v = SCAR_LANG_DEFAULT_ES;
        if (l && (l[0] == 'e' || l[0] == 'E')) {
            if (l[1] == 's' || l[1] == 'S') v = 1;
            else if (l[1] == 'n' || l[1] == 'N') v = 0;
        }
        __atomic_store_n(&scarlib_lang_cache, v, __ATOMIC_RELAXED);
    }
    return v;
}
#define SCAR_TR(en, es) (scarlib_lang_es() ? (es) : (en))

#define SCAR_PROC_SEP '\x1f'
#define SCAR_PROC_MAX_ARGS 256

// Writes a message to fd without going through stdio (we are in the child, after fork).
static void escribir(int fd, const char *a, const char *b, const char *c) {
    const char *partes[3] = {a, b, c};
    for (int i = 0; i < 3; i++) {
        if (!partes[i]) continue;
        size_t n = strlen(partes[i]);
        while (n > 0) {
            ssize_t w = write(fd, partes[i], n);
            if (w <= 0) return;
            partes[i] += w;
            n -= (size_t)w;
        }
    }
}

int scar_proc_spawn(const char *args, const char *salida, const char *carpeta, int anexar) {
    if (!args || !salida || !args[0]) return -1;
    // the arguments are split BEFORE the fork (in the parent malloc can be used safely)
    char *copia = strdup(args);
    if (!copia) return -1;
    char *argv[SCAR_PROC_MAX_ARGS + 1];
    int n = 0;
    char *p = copia;
    argv[n++] = p;
    for (; *p; p++) {
        if (*p == SCAR_PROC_SEP) {
            *p = '\0';
            if (n >= SCAR_PROC_MAX_ARGS) { free(copia); return -1; }
            argv[n++] = p + 1;
        }
    }
    argv[n] = NULL;
    if (argv[0][0] == '\0') { free(copia); return -1; }

    (void)scarlib_lang_es();  // before the fork: the child does not call getenv
    pid_t pid = fork();
    if (pid < 0) { free(copia); return -1; }
    if (pid == 0) {
        setpgid(0, 0);
        int flags = O_WRONLY | O_CREAT | (anexar ? O_APPEND : O_TRUNC);
        int fd = open(salida, flags, 0644);
        int nul = open("/dev/null", O_RDONLY);
        if (fd < 0 || nul < 0) _exit(127);
        dup2(nul, 0);
        dup2(fd, 1);
        dup2(fd, 2);
        close(fd);
        close(nul);
        if (carpeta && carpeta[0] && chdir(carpeta) != 0) {
            escribir(2, SCAR_TR("could not enter the folder ", "no se pudo entrar a la carpeta "), carpeta, "\n");
            _exit(127);
        }
        execvp(argv[0], argv);
        escribir(2, SCAR_TR("could not run ", "no se pudo ejecutar "), argv[0], ": ");
        escribir(2, strerror(errno), "\n", NULL);
        _exit(127);
    }
    free(copia);
    setpgid(pid, pid);  // in case the child has not done it yet
    return (int)pid;
}

int scar_proc_state(int pid) {
    int st = 0;
    pid_t r = waitpid((pid_t)pid, &st, WNOHANG);
    if (r == 0) return -1;
    if (r < 0) return -2;
    if (WIFEXITED(st)) return WEXITSTATUS(st);
    if (WIFSIGNALED(st)) return 128 + WTERMSIG(st);
    return -1;
}

static int sigue_vivo(int pid) {  // not reaped: the state is asked for later with scar_proc_state
    return kill(-(pid_t)pid, 0) == 0;
}

int scar_proc_matar(int pid) {
    if (pid <= 1) return 1;
    kill(-(pid_t)pid, SIGTERM);
    for (int i = 0; i < 20; i++) {  // up to 100 ms for it to close by itself
        if (!sigue_vivo(pid)) return 0;
        usleep(5000);
    }
    kill(-(pid_t)pid, SIGKILL);
    return 0;
}

// scar_proc_esperar(pid, ms) -> i32: waits up to `ms` milliseconds for it to end; returns the same as
// scar_proc_state (-1 if it is still running after waiting). Useful for short commands (an `ls`).
int scar_proc_esperar(int pid, int ms) {
    int r = scar_proc_state(pid);
    int esperado = 0;
    while (r == -1 && esperado < ms) {
        usleep(2000);
        esperado += 2;
        r = scar_proc_state(pid);
    }
    return r;
}

// scar_proc_newest(a, b) -> i32: 1 if `a` exists and was modified after `b` (or `b` does not exist);
// 0 otherwise. What `[ a -nt b ]` used to do in the shell (is the binary up to date with the .scar?).
int scar_proc_newest(const char *a, const char *b) {
    struct stat sa, sb;
    if (!a || !b || stat(a, &sa) != 0) return 0;
    if (stat(b, &sb) != 0) return 1;
    if (sa.st_mtim.tv_sec != sb.st_mtim.tv_sec) return sa.st_mtim.tv_sec > sb.st_mtim.tv_sec;
    return sa.st_mtim.tv_nsec > sb.st_mtim.tv_nsec;
}
