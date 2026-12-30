// scarhttp.c — minimal HTTP(S) shim over libcurl for SCAR. Same spirit as scarsdl.c: C does only what
// SCAR cannot do by itself (TLS and HTTP); everything else -- building the URL, reading
// the JSON, interpreting the data -- is done in SCAR.
//
// The response is saved to a file and SCAR reads it with File.read_bytes():
// that way the body may carry any byte (UTF-8, or a 0) and SCAR walks it
// by index without converting it to str.
//
//   extern "C" fn scar_http_to_file(url: str, headers: str, path: str) -> i32 from "scarhttp"
//       GET of `url`; `headers`: "Name: value" lines separated by "\n"
//       ("" = none). Returns the HTTP code (200, 404...) or -1 if the request
//       could not be made (no network, DNS, TLS, 15 s timeout); the
//       detail is left in scar_http_error().
//   extern "C" fn scar_http_error() -> str from "scarhttp"
//   extern "C" fn scar_clock_utc() -> f64 from "scarhttp"
//       seconds since 1970-01-01 UTC (the wall clock; SCAR's now() is
//       monotonic and is no good for dates).
//   extern "C" fn scar_local_offset() -> i32 from "scarhttp"
//       seconds east of UTC of the machine's local time (Chile: -10800
//       or -14400).
//   extern "C" fn scar_http_cancel() -> i32 from "scarhttp"
//       cuts the requests in progress (in at most ~1 s) and makes the ones that
//       come later fail (-1, "cancelled"): to close the program without waiting for
//       the timeout of a server that does not answer.
//
// Fit for several threads at once (each task with its request): curl_global_init
// only once, one handle per request, no signals, the error per thread. For
// that the program declares it `extern lib "scarhttp" in_process`: in the isolated
// worker, all the calls would go through a single process, one at a time.
//
// Compile: gcc -shared -fPIC native/scarhttp.c -o libscarhttp.so -lcurl

#define _DEFAULT_SOURCE
#include <curl/curl.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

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

static pthread_once_t g_curl_once = PTHREAD_ONCE_INIT;
static void start_curl(void) { curl_global_init(CURL_GLOBAL_DEFAULT); }

// one message per thread: two tasks may make requests at once
static __thread char g_error[256] = "";

const char *scar_http_error(void) { return g_error; }

static atomic_int g_cancelled = 0;

int scar_http_cancel(void) {
    atomic_store(&g_cancelled, 1);
    return 0;
}

// curl calls it at least once per second, also while waiting for the response:
// non-zero cuts the request (CURLE_ABORTED_BY_CALLBACK).
static int progress(void *p, curl_off_t a, curl_off_t b, curl_off_t c, curl_off_t d) {
    (void)p; (void)a; (void)b; (void)c; (void)d;
    return atomic_load(&g_cancelled) ? 1 : 0;
}

static size_t write_out(void *ptr, size_t size, size_t n, void *f) {
    return fwrite(ptr, size, n, (FILE *)f);
}

int scar_http_to_file(const char *url, const char *headers, const char *path) {
    pthread_once(&g_curl_once, start_curl);
    g_error[0] = 0;
    if (atomic_load(&g_cancelled)) {
        snprintf(g_error, sizeof g_error, "cancelado");
        return -1;
    }
    FILE *f = fopen(path, "wb");
    if (!f) {
        snprintf(g_error, sizeof g_error, SCAR_TR("could not write %s", "no se pudo escribir %s"), path);
        return -1;
    }
    CURL *c = curl_easy_init();
    if (!c) {
        fclose(f);
        snprintf(g_error, sizeof g_error, SCAR_TR("curl_easy_init failed", "curl_easy_init falló"));
        return -1;
    }
    struct curl_slist *list = NULL;
    if (headers && *headers) {
        // strtok_r and not strtok: strtok keeps its position in a global
        // variable, and two tasks making requests at once (usgs_vivo and mar_vivo in
        // sismografo_vivo) stepped on each other's walk (a data race TSan saw).
        char *copy = strdup(headers), *rest = NULL;
        for (char *l = strtok_r(copy, "\n", &rest); l; l = strtok_r(NULL, "\n", &rest))
            if (*l) list = curl_slist_append(list, l);
        free(copy);
    }
    curl_easy_setopt(c, CURLOPT_URL, url);
    curl_easy_setopt(c, CURLOPT_HTTPHEADER, list);
    curl_easy_setopt(c, CURLOPT_WRITEFUNCTION, write_out);
    curl_easy_setopt(c, CURLOPT_WRITEDATA, f);
    curl_easy_setopt(c, CURLOPT_TIMEOUT, 15L);
    curl_easy_setopt(c, CURLOPT_CONNECTTIMEOUT, 8L);
    curl_easy_setopt(c, CURLOPT_FOLLOWLOCATION, 1L);
    curl_easy_setopt(c, CURLOPT_NOSIGNAL, 1L);  // threads: no timeout signals
    curl_easy_setopt(c, CURLOPT_NOPROGRESS, 0L);
    curl_easy_setopt(c, CURLOPT_XFERINFOFUNCTION, progress);
    curl_easy_setopt(c, CURLOPT_USERAGENT, "sismografo-scar/1.0");
    // local addresses never go through a proxy from the environment (HTTP_PROXY/HTTPS_PROXY)
    curl_easy_setopt(c, CURLOPT_NOPROXY, "localhost,127.0.0.1,::1");
    CURLcode r = curl_easy_perform(c);
    long code = 0;
    curl_easy_getinfo(c, CURLINFO_RESPONSE_CODE, &code);
    curl_slist_free_all(list);
    curl_easy_cleanup(c);
    fclose(f);
    if (r == CURLE_ABORTED_BY_CALLBACK) {
        snprintf(g_error, sizeof g_error, "cancelado");
        return -1;
    }
    if (r != CURLE_OK) {
        snprintf(g_error, sizeof g_error, "%s", curl_easy_strerror(r));
        return -1;
    }
    return (int)code;
}

// ---- full requests for lib/https.scar ----------------------------------------------------
// A request with any method, headers and body (bytes). Everything stays in the thread's buffers
// (like the error): the HTTP code comes back as the result, and the response is collected with
// scar_http_length / scar_http_copy (SCAR creates the Vec with the exact length, C fills it).
//
//   extern "C" fn scar_https_request(body: Vec<i32>, method: str, url: str, headers: str,
//                                   redirects: i32, seconds: i32, ca: str) -> i32 from "scarhttp"
//       `body`: the bytes to send (empty = no body). `redirects`: how many to follow (0 =
//       none; curl follows them: 301/302/303 switch to GET, 307/308 keep method and body, and on
//       a change of server Authorization is not sent). `seconds`: maximum time. `ca`: file
//       with the trusted certificates ("" = the system's). The certificate and the server's name
//       are ALWAYS verified. Returns the HTTP code or -1 (detail in scar_http_error()).
//   extern "C" fn scar_http_length(what: i32) -> i32          // 0 body, 1 headers of all the hops
//   extern "C" fn scar_http_copy(dest: Vec<i32>, what: i32) -> i32   // fills `dest` (one byte per integer)
//   extern "C" fn scar_http_url_final() -> str                // the URL after the redirects
//   extern "C" fn scar_http_error_connection() -> i32           // 1 if the failure was not being able to connect (it can be retried)

#define SCAR_HTTP_MAX_RESP (256L * 1024 * 1024)

typedef struct { unsigned char *p; size_t n; int full; } Acc;
static __thread Acc g_body_r = {0}, g_cab_r = {0};
static __thread char g_url_final[2048] = "";
static __thread int g_err_connection = 0;

static size_t accumulate(void *ptr, size_t size, size_t n, void *dest) {
    Acc *a = (Acc *)dest;
    size_t k = size * n;
    if (a->n + k > (size_t)SCAR_HTTP_MAX_RESP) { a->full = 1; return 0; }
    unsigned char *q = realloc(a->p, a->n + k + 1);
    if (!q) { a->full = 1; return 0; }
    a->p = q;
    memcpy(a->p + a->n, ptr, k);
    a->n += k;
    return k;
}

static void empty(Acc *a) { free(a->p); a->p = NULL; a->n = 0; a->full = 0; }

#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wdeprecated-declarations"
int scar_https_request(const int32_t *body, int64_t body_len, const char *method, const char *url,
                      const char *headers, int redirections, int seconds, const char *ca) {
    pthread_once(&g_curl_once, start_curl);
    g_error[0] = 0;
    g_url_final[0] = 0;
    g_err_connection = 0;
    empty(&g_body_r);
    empty(&g_cab_r);
    if (atomic_load(&g_cancelled)) {
        snprintf(g_error, sizeof g_error, "cancelado");
        return -1;
    }
    CURL *c = curl_easy_init();
    if (!c) {
        snprintf(g_error, sizeof g_error, SCAR_TR("curl_easy_init failed", "curl_easy_init falló"));
        return -1;
    }
    unsigned char *data = NULL;
    if (body_len > 0) {
        data = malloc((size_t)body_len);
        if (!data) {
            curl_easy_cleanup(c);
            snprintf(g_error, sizeof g_error, SCAR_TR("out of memory for the body", "sin memoria para el cuerpo"));
            return -1;
        }
        for (int64_t i = 0; i < body_len; i++) data[i] = (unsigned char)(body[i] & 255);
    }
    struct curl_slist *list = NULL;
    if (headers && *headers) {
        char *copy = strdup(headers), *rest = NULL;
        for (char *l = strtok_r(copy, "\n", &rest); l; l = strtok_r(NULL, "\n", &rest))
            if (*l) list = curl_slist_append(list, l);
        free(copy);
    }
    const char *m = (method && *method) ? method : "GET";
    curl_easy_setopt(c, CURLOPT_URL, url);
    if (strcmp(m, "HEAD") == 0) {
        curl_easy_setopt(c, CURLOPT_NOBODY, 1L);
    } else if (body_len > 0 || strcmp(m, "POST") == 0 || strcmp(m, "PUT") == 0 || strcmp(m, "PATCH") == 0) {
        curl_easy_setopt(c, CURLOPT_POSTFIELDS, data ? (char *)data : "");
        curl_easy_setopt(c, CURLOPT_POSTFIELDSIZE_LARGE, (curl_off_t)(body_len > 0 ? body_len : 0));
        if (strcmp(m, "POST") != 0) curl_easy_setopt(c, CURLOPT_CUSTOMREQUEST, m);
    } else if (strcmp(m, "GET") != 0) {
        curl_easy_setopt(c, CURLOPT_CUSTOMREQUEST, m);
    }
    curl_easy_setopt(c, CURLOPT_HTTPHEADER, list);
    curl_easy_setopt(c, CURLOPT_WRITEFUNCTION, accumulate);
    curl_easy_setopt(c, CURLOPT_WRITEDATA, &g_body_r);
    curl_easy_setopt(c, CURLOPT_HEADERFUNCTION, accumulate);
    curl_easy_setopt(c, CURLOPT_HEADERDATA, &g_cab_r);
    curl_easy_setopt(c, CURLOPT_TIMEOUT, (long)(seconds > 0 ? seconds : 30));
    curl_easy_setopt(c, CURLOPT_CONNECTTIMEOUT, 10L);
    curl_easy_setopt(c, CURLOPT_FOLLOWLOCATION, redirections > 0 ? 1L : 0L);
    curl_easy_setopt(c, CURLOPT_MAXREDIRS, (long)redirections);
    curl_easy_setopt(c, CURLOPT_POSTREDIR, 0L);  // 301/302/303 -> GET; 307/308 keep the method
    curl_easy_setopt(c, CURLOPT_PROTOCOLS, (long)(CURLPROTO_HTTP | CURLPROTO_HTTPS));
    curl_easy_setopt(c, CURLOPT_REDIR_PROTOCOLS, (long)(CURLPROTO_HTTP | CURLPROTO_HTTPS));
    curl_easy_setopt(c, CURLOPT_ACCEPT_ENCODING, "");  // gzip/deflate/br if available: curl decodes them by itself
    curl_easy_setopt(c, CURLOPT_NOSIGNAL, 1L);
    curl_easy_setopt(c, CURLOPT_NOPROGRESS, 0L);
    curl_easy_setopt(c, CURLOPT_XFERINFOFUNCTION, progress);
    curl_easy_setopt(c, CURLOPT_USERAGENT, "scar-https/1.0");
    curl_easy_setopt(c, CURLOPT_SSL_VERIFYPEER, 1L);
    curl_easy_setopt(c, CURLOPT_SSL_VERIFYHOST, 2L);
    curl_easy_setopt(c, CURLOPT_NOPROXY, "localhost,127.0.0.1,::1");
    if (ca && *ca) curl_easy_setopt(c, CURLOPT_CAINFO, ca);
    CURLcode r = curl_easy_perform(c);
    long code = 0;
    curl_easy_getinfo(c, CURLINFO_RESPONSE_CODE, &code);
    char *end = NULL;
    if (curl_easy_getinfo(c, CURLINFO_EFFECTIVE_URL, &end) == CURLE_OK && end)
        snprintf(g_url_final, sizeof g_url_final, "%s", end);
    curl_slist_free_all(list);
    curl_easy_cleanup(c);
    free(data);
    if (r == CURLE_ABORTED_BY_CALLBACK) {
        snprintf(g_error, sizeof g_error, "cancelado");
        return -1;
    }
    if (g_body_r.full || g_cab_r.full) {
        snprintf(g_error, sizeof g_error, SCAR_TR("the response exceeds the maximum (256 MB)", "la respuesta pasa del máximo (256 MB)"));
        return -1;
    }
    if (r == CURLE_TOO_MANY_REDIRECTS) {  // curl's text changes between versions: a fixed one
        snprintf(g_error, sizeof g_error, SCAR_TR("too many redirects (more than %d)", "demasiadas redirecciones (más de %d)"), redirections);
        return -1;
    }
    if (r != CURLE_OK) {
        snprintf(g_error, sizeof g_error, "%s", curl_easy_strerror(r));
        if (r == CURLE_COULDNT_CONNECT || r == CURLE_COULDNT_RESOLVE_HOST) g_err_connection = 1;
        return -1;
    }
    return (int)code;
}
#pragma GCC diagnostic pop

int scar_http_length(int that) { return (int)(that == 0 ? g_body_r.n : g_cab_r.n); }

int scar_http_copy(int32_t *dest_path, int64_t n, int that) {
    Acc *a = that == 0 ? &g_body_r : &g_cab_r;
    int64_t k = n < (int64_t)a->n ? n : (int64_t)a->n;
    for (int64_t i = 0; i < k; i++) dest_path[i] = a->p[i];
    return (int)k;
}

const char *scar_http_url_final(void) { return g_url_final; }
int scar_http_error_connection(void) { return g_err_connection; }

double scar_clock_utc(void) {
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

int scar_local_offset(void) {
    time_t now_time = time(NULL);
    struct tm local;
    localtime_r(&now_time, &local);
    return (int)local.tm_gmtoff;
}
