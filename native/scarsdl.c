// scarsdl.c — the thin layer over SDL2 used by SCAR's graphics and sound
// libraries (lib/gui, lib/screen, lib/speaker...). SCAR only sees
// extern "C" functions with flat signatures: integers, str, and an opaque pointer
// for the window (`extern type SDLWindow`). No SDL struct crosses by
// value: SDL_Event or SDL_Rect stay whole on this side.
//
// Buttons: scar_sdl_on_click() registers a rectangle and a SCAR fn value
// (fn(i32, i32)) that C calls directly when a click lands inside. The
// hit-test lives in scar_sdl_poll_event(): a click outside every registered
// button still returns code 1, for the program that does its
// own hit-test.
//
// A single live window at a time: the window and the renderer are statics of the
// module. For several, the opaque handle would have to point to a struct of its own
// {SDL_Window*, SDL_Renderer*} instead of being the SDL_Window* itself.

#ifdef _WIN32
// On Windows `main` is provided by the C SCAR generates, not by SDL2main: without this
// SDL redefines `main` as `SDL_main` and asks to link -lSDL2main.
#define SDL_MAIN_HANDLED
#endif
#include <SDL2/SDL.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "scarfont.h"
#include "scarfont_mono.h"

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

// Runs with nobody watching (CI, tests) -- no program
// changes because of this, everything is controlled with environment variables:
//   SDL_VIDEODRIVER=dummy  (SDL's) a window without a screen; the renderer falls back
//                          to the software one (see scar_sdl_create_window).
//   DBUS_SESSION_BUS_ADDRESS=disabled: and DBUS_SYSTEM_BUS_ADDRESS=disabled:
//                          (libdbus's) SDL_Init does not connect to the desktop's
//                          buses; the tests do not talk to anything
//                          outside (see scripts/ci.py).
//   SCAR_SDL_MAX_FRAMES=N  after N scar_sdl_present(), poll_event()
//                          returns 2 (window close) once per frame
//                          and 0 until the next present: the program ends
//                          by itself, along its normal path, and a loop that drains
//                          events until 0 does not keep spinning forever.
//   SCAR_SDL_CAPTURE=a.bmp frame N is saved to a.bmp before
//                          being shown (to check what was drawn).
static long g_max_frames = -1;   // -1 = no limit
static long g_frames = 0;
static const char *g_capture = NULL;
static int g_closing_delivered = 0;  // the 2 of this frame was already returned

static void load_script(const char *path);

static void read_environment(void) {
    const char *m = getenv("SCAR_SDL_MAX_FRAMES");
    g_max_frames = (m && *m) ? strtol(m, NULL, 10) : -1;
    g_frames = 0;
    const char *c = getenv("SCAR_SDL_CAPTURE");
    g_capture = (c && *c) ? c : NULL;
    const char *gu = getenv("SCAR_SDL_SCRIPT");
    if (gu && *gu) load_script(gu);
}

static int reached_limit(void) {
    return g_max_frames >= 0 && g_frames >= g_max_frames;
}

// The exact C type the compiler emits (_fn_c_type) for
// `fn(i32, i32) -> void` on SCAR's side -- same layout, so a
// pointer received here can be invoked as is, without any cast or
// wrapper in between (C already resolves applying a function
// pointer the same as a function name).
typedef void (*ScarClickHandler)(int, int);

// Fixed registry of buttons: each one is a rectangle + the handler to
// invoke when a click lands inside. Small capacity on purpose, like
// "a single live window": the layout of many controls is done by
// lib/gui in SCAR, not by this registry.
#define SCAR_MAX_BUTTONS 8
static struct {
    int x, y, w, h;
    ScarClickHandler handler;
} g_buttons[SCAR_MAX_BUTTONS];
static int g_n_buttons = 0;

// scar_sdl_on_click(x, y, w, h, handler) -> i32 (0 = registered ok,
// 1 = registry full). Must be called BEFORE entering the event loop
// (once per button, not per frame) -- scar_sdl_poll_event() checks
// this registry on each click it detects.
int scar_sdl_on_click(int x, int y, int w, int h, ScarClickHandler handler) {
    if (g_n_buttons >= SCAR_MAX_BUTTONS) return 1;
    g_buttons[g_n_buttons].x = x;
    g_buttons[g_n_buttons].y = y;
    g_buttons[g_n_buttons].w = w;
    g_buttons[g_n_buttons].h = h;
    g_buttons[g_n_buttons].handler = handler;
    g_n_buttons++;
    return 0;
}

static SDL_Window   *g_win = NULL;
static SDL_Renderer *g_ren = NULL;
static SDL_Texture *g_tex_px = NULL;    // the one of scar_sdl_pixels (at the end)
static int g_tex_w = 0, g_tex_h = 0;
static SDL_Texture *g_tex_big = NULL;   // the one of scar_sdl_pixels_smooth
static int g_big_w = 0, g_big_h = 0;
static SDL_AudioDeviceID g_audio = 0;   // the one of scar_sdl_play (at the end)
static int g_audio_channels = 0, g_audio_rate = 0;

static void release_audio(void) {
    if (g_audio != 0) { SDL_CloseAudioDevice(g_audio); g_audio = 0; }
    g_audio_channels = g_audio_rate = 0;
}

// scar_sdl_init() -> i32 (0 = ok, !=0 = error; the detail from SDL_GetError()
// goes to stderr).
int scar_sdl_init(void) {
#ifdef _WIN32
    SDL_SetMainReady();   // with SDL_MAIN_HANDLED: we tell it main is already running
#endif
    if (SDL_Init(SDL_INIT_VIDEO) != 0) {
        fprintf(stderr, "scar_sdl_init: %s\n", SDL_GetError());
        return 1;
    }
    read_environment();
    g_n_buttons = 0;  // Clears the button registry of a
                       // previous run in the same process (defensive,
                       // the minimal milestone never calls scar_sdl_init()
                       // twice in practice).
    return 0;
}

// scar_sdl_create_window(w, h) -> SDLWindow (opaque void* in SCAR).
// Returns NULL on error -- the NULL check stays on SCAR's side
// like gzopen()/Result<GzFile> (see test_ffi_gzip.scar), although here
// we still return the raw pointer, not Result<SDLWindow>: the minimal
// milestone does not need it, it can be added later with the same pattern.
void *scar_sdl_create_window(int w, int h) {
    g_win = SDL_CreateWindow("SCAR GUI", SDL_WINDOWPOS_CENTERED,
                             SDL_WINDOWPOS_CENTERED, w, h, SDL_WINDOW_SHOWN);
    if (!g_win) {
        fprintf(stderr, "scar_sdl_create_window: %s\n", SDL_GetError());
        return NULL;
    }
    SDL_StartTextInput();  // what is typed arrives as text (scar_sdl_written)
    Uint32 flags_ren = SDL_RENDERER_ACCELERATED;
    if (getenv("SCAR_SDL_VSYNC")) flags_ren |= SDL_RENDERER_PRESENTVSYNC;  // opt-in: avoids tearing
    g_ren = SDL_CreateRenderer(g_win, -1, flags_ren);
    if (!g_ren) {
        // without acceleration (SDL_VIDEODRIVER=dummy, remote desktop...):
        // the software renderer draws exactly the same
        g_ren = SDL_CreateRenderer(g_win, -1, SDL_RENDERER_SOFTWARE);
    }
    if (g_ren) SDL_SetRenderDrawBlendMode(g_ren, SDL_BLENDMODE_BLEND);  // the alpha of the colors is respected
    if (!g_ren) {
        fprintf(stderr, "scar_sdl_create_window (renderer): %s\n", SDL_GetError());
        SDL_DestroyWindow(g_win);
        g_win = NULL;
        return NULL;
    }
    return (void *)g_win;
}

// Last registered click -- read by scar_sdl_mouse_x()/_y() after
// scar_sdl_poll_event() returns 1. Simple state on purpose: the
// minimal milestone needs no more than "where the last click was".
static int g_last_x = 0;
static int g_last_y = 0;

// scar_sdl_poll_event() -> i32: drains ONE event from SDL's queue per
// call (like SDL_PollEvent) and translates it into a small code:
//   0 = nothing pending (call again next frame)
//   1 = mouse click WITHOUT a registered button at those coordinates --
//       coords in _mouse_x()/_mouse_y(), the same path as always for
//       whoever wants to keep doing their own hit-test in SCAR (see
//       62_gui_button.scar)
//   2 = request to close the window (SDL_QUIT, or a click on the X)
//   3 = any other event (key, resize, etc. -- ignored for now)
//   4 = mouse click that DID land inside a button registered with
//       scar_sdl_on_click() -- the handler was ALREADY invoked in here,
//       before returning the code (a real callback, not
//       polling); SCAR does not have to do anything else with this event.
// SCAR drains the queue by calling this in a loop until it returns 0, inside
// its own frame loop -- without needing SDL_Event as a type.
int scar_sdl_poll_event(void) {
    SDL_Event e;
    if (reached_limit()) {
        if (g_closing_delivered) return 0;
        g_closing_delivered = 1;
        return 2;
    }
    if (!SDL_PollEvent(&e)) return 0;
    if (e.type == SDL_QUIT) return 2;
    if (e.type == SDL_MOUSEBUTTONDOWN && e.button.button == SDL_BUTTON_LEFT) {
        g_last_x = e.button.x;
        g_last_y = e.button.y;
        // hit-test against the button registry BEFORE
        // returning the usual code -- if it lands inside one,
        // invoke its handler right here (a real callback, see the typedef
        // ScarClickHandler further above) and return 4 instead of 1. They are
        // tried in registration order and it stops at the first match
        // (the same simple approach SCAR already used by hand in
        // 62_gui_button.scar, only now C does it).
        for (int i = 0; i < g_n_buttons; i++) {
            if (g_last_x >= g_buttons[i].x && g_last_x <= g_buttons[i].x + g_buttons[i].w &&
                g_last_y >= g_buttons[i].y && g_last_y <= g_buttons[i].y + g_buttons[i].h) {
                g_buttons[i].handler(g_last_x, g_last_y);
                return 4;
            }
        }
        return 1;
    }
    return 3;
}

// scar_sdl_key_down(scancode) -> i32: 1 if the key is pressed right
// now, 0 if not. New (Pong): reads SDL's keyboard state instead of
// translating events, so SCAR can ask "is W pressed?"
// every frame without keeping count of the key up/down events.
// `scancode` is an SDL_Scancode (W=26, S=22, up arrow=82, down=81,
// P=19, R=21, 1=30, 2=31, space=44, ESC=41). The state is updated
// when the events are drained with scar_sdl_poll_event(), so SCAR
// must call poll_event() every frame (as it already does).
static unsigned char g_down_script[SDL_NUM_SCANCODES];  // keys the script keeps pressed
int scar_sdl_key_down(int scancode) {
    int n = 0;
    const Uint8 *k = SDL_GetKeyboardState(&n);
    if (scancode >= 0 && scancode < SDL_NUM_SCANCODES && g_down_script[scancode]) return 1;
    if (!k || scancode < 0 || scancode >= n) return 0;
    return k[scancode] ? 1 : 0;
}

// scar_sdl_ticks() -> i32: milliseconds since SDL started (wraps around at ~24 days; whoever
// uses it subtracts two readings, which keeps working across the wrap). For lib/game's fixed step loop.
int scar_sdl_ticks(void) { return (int)(SDL_GetTicks() & 0x7fffffffu); }

int scar_sdl_mouse_x(void) { return g_last_x; }
int scar_sdl_mouse_y(void) { return g_last_y; }

// Background color for scar_sdl_clear(): gray (30,30,30,255) until
// someone calls scar_sdl_set_clear_color().
static Uint8 g_clear_r = 30, g_clear_g = 30, g_clear_b = 30, g_clear_a = 255;

// scar_sdl_clear() -> i32: clears the frame to the configured background color
// (gray by default, see g_clear_* above).
int scar_sdl_clear(void) {
    if (!g_ren) return 0;  // the window was already closed (a program that closes in the middle of the frame)
    SDL_SetRenderDrawColor(g_ren, g_clear_r, g_clear_g, g_clear_b, g_clear_a);
    SDL_RenderClear(g_ren);
    return 0;
}

// scar_sdl_set_clear_color(r, g, b, a) -> i32: changes the color
// scar_sdl_clear() uses in the following calls. Without calling it, gray.
int scar_sdl_set_clear_color(int r, int g, int b, int a) {
    g_clear_r = (Uint8)r;
    g_clear_g = (Uint8)g;
    g_clear_b = (Uint8)b;
    g_clear_a = (Uint8)a;
    return 0;
}

// scar_sdl_draw_rect(x, y, w, h) -> i32: the "button" is this -- a
// solid rectangle. SCAR owns the decision of where and compares against
// mouse_x()/mouse_y() to know whether the click landed inside; there is no
// "widget" concept on C's side. The color is fixed (steel blue).
int scar_sdl_draw_rect(int x, int y, int w, int h) {
    if (!g_ren) return 0;
    SDL_Rect r = { x, y, w, h };
    SDL_SetRenderDrawColor(g_ren, 70, 130, 180, 255);
    SDL_RenderFillRect(g_ren, &r);
    return 0;
}

// scar_sdl_draw_rect_color(x, y, w, h, r, g, b, a) -> i32: like draw_rect(),
// with the color of each call (does not touch g_clear_*).
int scar_sdl_draw_rect_color(int x, int y, int w, int h,
                              int r, int g, int b, int a) {
    if (!g_ren) return 0;
    SDL_Rect rect = { x, y, w, h };
    SDL_SetRenderDrawColor(g_ren, (Uint8)r, (Uint8)g, (Uint8)b, (Uint8)a);
    SDL_RenderFillRect(g_ren, &rect);
    return 0;
}

// Saves what was drawn in the current frame (before present: afterwards, the
// content of the buffer is undefined for SDL).
static void capture_frame(const char *path) {
    int w = 0, h = 0;
    if (!g_ren || SDL_GetRendererOutputSize(g_ren, &w, &h) != 0 || w <= 0 || h <= 0) return;
    SDL_Surface *s = SDL_CreateRGBSurfaceWithFormat(0, w, h, 32, SDL_PIXELFORMAT_ARGB8888);
    if (!s) return;
    if (SDL_RenderReadPixels(g_ren, NULL, SDL_PIXELFORMAT_ARGB8888, s->pixels, s->pitch) == 0) {
        if (SDL_SaveBMP(s, path) != 0)
            fprintf(stderr, SCAR_TR("scar_sdl: could not save %s: %s\n", "scar_sdl: no se pudo guardar %s: %s\n"), path, SDL_GetError());
    } else {
        fprintf(stderr, SCAR_TR("scar_sdl: could not read the frame: %s\n", "scar_sdl: no se pudo leer el frame: %s\n"), SDL_GetError());
    }
    SDL_FreeSurface(s);
}

int scar_sdl_present(void) {
    g_frames++;
    g_closing_delivered = 0;
    if (g_capture && g_max_frames >= 0 && g_frames == g_max_frames) capture_frame(g_capture);
    if (g_ren) SDL_RenderPresent(g_ren);
    return 0;
}

// scar_sdl_delay(ms) -> i32: frame sleep (avoids the polling loop at
// 100% CPU). SDL_Delay is not exposed unwrapped for the
// same reasons as the rest of this list: keeping SCAR from seeing
// any SDL type, not even one as small as Uint32.
int scar_sdl_delay(int ms) {
    SDL_Delay((Uint32)ms);
    return 0;
}

// scar_sdl_destroy_window(win) -> i32: counterpart of create_window, to
// use with `own SDLWindow` in the extern signature (same pattern as
// gzclose(own GzFile) in test_ffi_gzip.scar) -- SCAR cannot use
// the handle again after this, the checker already enforces it.
static void release_atlas(void);

int scar_sdl_destroy_window(void *win) {
    (void)win; // today it is always g_win (a single live window, see above)
    release_atlas();
    if (g_tex_px) { SDL_DestroyTexture(g_tex_px); g_tex_px = NULL; g_tex_w = g_tex_h = 0; }
    if (g_tex_big) { SDL_DestroyTexture(g_tex_big); g_tex_big = NULL; g_big_w = g_big_h = 0; }
    if (g_ren) { SDL_DestroyRenderer(g_ren); g_ren = NULL; }
    if (g_win) { SDL_DestroyWindow(g_win); g_win = NULL; }
    return 0;
}

int scar_sdl_quit(void) {
    release_audio();
    SDL_Quit();
    return 0;
}


// ===========================================================================
// Text, drawing and per-frame input, for SCAR's
// graphics library (lib/gui.scar). All with flat signatures (i32 and
// str), like the rest of this file. The functions above stay
// the same: the games and examples 62/88/89/95 do not change.
// ===========================================================================

// ---- text -----------------------------------------------------------------
// The font comes rasterized in scarfont.h (tests/gen_font.py): no
// SDL_ttf and no installed font are needed. Per size, the first time it
// is drawn, a texture is built with all the glyphs in white with their alpha; each letter
// is a piece of that texture painted with the requested color.

static SDL_Texture *g_atlas[SCAR_FONT_NSIZES];
static int g_atlas_x[SCAR_FONT_NSIZES][SCAR_FONT_NGLYPHS];
// the fixed-width font (scarfont_mono.h), for the text of code editors
static SDL_Texture *g_atlas_m[SCAR_MONO_NSIZES];
static int g_atlas_x_m[SCAR_MONO_NSIZES][SCAR_FONT_NGLYPHS];
static int g_index[256];      // code < 256 -> glyph (-1 if there is none)
static int g_index_ready = 0;

static void build_index(void) {
    if (g_index_ready) return;
    for (int i = 0; i < 256; i++) g_index[i] = -1;
    const ScarGlyph *gs = scar_fonts[0].glyphs;
    for (int i = 0; i < SCAR_FONT_NGLYPHS; i++)
        if (gs[i].cp < 256) g_index[gs[i].cp] = i;
    g_index_ready = 1;
}

static int glyph_of(uint32_t cp) {
    build_index();
    if (cp < 256 && g_index[cp] >= 0) return g_index[cp];
    if (cp >= 256) {  // the few beyond Latin-1 (€, –, “...), after the 256
        for (int i = 0; i < SCAR_FONT_NGLYPHS; i++)
            if (scar_fonts[0].glyphs[i].cp == cp) return i;
    }
    return g_index['?'];
}

// The next character of a UTF-8 text; advances *p. A byte that does not form a
// valid character counts as one and is drawn as '?'.
static uint32_t next_cp(const unsigned char **p) {
    const unsigned char *s = *p;
    uint32_t c = s[0];
    int n = c < 0x80 ? 1 : (c & 0xE0) == 0xC0 ? 2 : (c & 0xF0) == 0xE0 ? 3 : (c & 0xF8) == 0xF0 ? 4 : 0;
    if (n == 0) { *p = s + 1; return '?'; }
    if (n == 1) { *p = s + 1; return c; }
    uint32_t cp = c & (0x7F >> n);
    for (int i = 1; i < n; i++) {
        if ((s[i] & 0xC0) != 0x80) { *p = s + 1; return '?'; }
        cp = (cp << 6) | (s[i] & 0x3F);
    }
    *p = s + n;
    return cp;
}

// A font (the normal one or the fixed-width one): its sizes, and its glyph texture per size.
typedef struct {
    const ScarFont *f;
    int n;
    SDL_Texture **atlas;
    int (*atlas_x)[SCAR_FONT_NGLYPHS];
} Font;

static Font font_normal(void) {
    Font r = { scar_fonts, SCAR_FONT_NSIZES, g_atlas, g_atlas_x };
    return r;
}

static Font font_mono(void) {
    Font r = { scar_fonts_mono, SCAR_MONO_NSIZES, g_atlas_m, g_atlas_x_m };
    return r;
}

static int size_in(const Font *fu, int size) {  // the closest available size
    int best = 0;
    for (int i = 1; i < fu->n; i++)
        if (abs(fu->f[i].size - size) < abs(fu->f[best].size - size)) best = i;
    return best;
}

static SDL_Texture *atlas_en(const Font *fu, int t) {
    if (fu->atlas[t] || !g_ren) return fu->atlas[t];
    const ScarFont *f = &fu->f[t];
    int width = 1, height = 1;
    for (int i = 0; i < SCAR_FONT_NGLYPHS; i++) {
        fu->atlas_x[t][i] = width;
        width += f->glyphs[i].w + 1;
        if (f->glyphs[i].h > height) height = f->glyphs[i].h;
    }
    SDL_Surface *sup = SDL_CreateRGBSurfaceWithFormat(0, width, height, 32, SDL_PIXELFORMAT_ARGB8888);
    if (!sup) return NULL;
    SDL_FillRect(sup, NULL, 0x00FFFFFF);
    for (int i = 0; i < SCAR_FONT_NGLYPHS; i++) {
        const ScarGlyph *g = &f->glyphs[i];
        for (int y = 0; y < g->h; y++)
            for (int x = 0; x < g->w; x++) {
                uint32_t k = g->pos + (uint32_t)(y * g->w + x);
                uint32_t a = (f->alpha[k / 2] >> ((k & 1) * 4)) & 15;
                uint32_t *px = (uint32_t *)((uint8_t *)sup->pixels + y * sup->pitch) + fu->atlas_x[t][i] + x;
                *px = ((a * 17) << 24) | 0x00FFFFFF;
            }
    }
    fu->atlas[t] = SDL_CreateTextureFromSurface(g_ren, sup);
    SDL_FreeSurface(sup);
    if (fu->atlas[t]) SDL_SetTextureBlendMode(fu->atlas[t], SDL_BLENDMODE_BLEND);
    return fu->atlas[t];
}

static void release_atlas(void) {
    for (int i = 0; i < SCAR_FONT_NSIZES; i++)
        if (g_atlas[i]) { SDL_DestroyTexture(g_atlas[i]); g_atlas[i] = NULL; }
    for (int i = 0; i < SCAR_MONO_NSIZES; i++)
        if (g_atlas_m[i]) { SDL_DestroyTexture(g_atlas_m[i]); g_atlas_m[i] = NULL; }
}

static int width_in(const Font *fu, const char *s, int size) {
    const ScarFont *f = &fu->f[size_in(fu, size)];
    const unsigned char *p = (const unsigned char *)s;
    int width = 0;
    while (p && *p) width += f->glyphs[glyph_of(next_cp(&p))].advance;
    return width;
}

static int text_in(const Font *fu, int x, int y, const char *s, int size, int r, int g, int b, int a) {
    int t = size_in(fu, size);
    const ScarFont *f = &fu->f[t];
    SDL_Texture *tx = atlas_en(fu, t);
    if (tx) {
        SDL_SetTextureColorMod(tx, (Uint8)r, (Uint8)g, (Uint8)b);
        SDL_SetTextureAlphaMod(tx, (Uint8)a);
    }
    const unsigned char *p = (const unsigned char *)s;
    int cx = x;
    while (p && *p) {
        int i = glyph_of(next_cp(&p));
        const ScarGlyph *gl = &f->glyphs[i];
        if (tx && gl->w && gl->h) {
            SDL_Rect start_at = { fu->atlas_x[t][i], 0, gl->w, gl->h };
            SDL_Rect toward = { cx + gl->dx, y + gl->dy, gl->w, gl->h };
            SDL_RenderCopy(g_ren, tx, &start_at, &toward);
        }
        cx += gl->advance;
    }
    return cx - x;
}

// scar_sdl_text_width(s, size) -> i32: how many pixels wide `s` is.
int scar_sdl_text_width(const char *s, int size) {
    Font fu = font_normal();
    return width_in(&fu, s, size);
}

// scar_sdl_text_height(size) -> i32: the height of a line of text.
int scar_sdl_text_height(int size) {
    Font fu = font_normal();
    return fu.f[size_in(&fu, size)].height;
}

// scar_sdl_text(x, y, s, size, r, g, b, a) -> i32: draws `s` with the top-left
// corner of the line at (x, y); returns the drawn width.
// A '\n' does not change lines (that is up to whoever draws).
int scar_sdl_text(int x, int y, const char *s, int size, int r, int g, int b, int a) {
    Font fu = font_normal();
    return text_in(&fu, x, y, s, size, r, g, b, a);
}

// The same with the fixed-width font (sizes 13, 16 and 20): each character takes the same width,
// so the columns of a code text stay aligned.
int scar_sdl_text_mono_width(const char *s, int size) {
    Font fu = font_mono();
    return width_in(&fu, s, size);
}

int scar_sdl_text_mono_height(int size) {
    Font fu = font_mono();
    return fu.f[size_in(&fu, size)].height;
}

int scar_sdl_text_mono(int x, int y, const char *s, int size, int r, int g, int b, int a) {
    Font fu = font_mono();
    return text_in(&fu, x, y, s, size, r, g, b, a);
}

// ---- drawing ------------------------------------------------------------------

int scar_sdl_title(const char *t) {
    if (g_win) SDL_SetWindowTitle(g_win, t ? t : "");
    return 0;
}

// An unfilled rectangle, `thickness` pixels inward.
int scar_sdl_edge(int x, int y, int w, int h, int thickness, int r, int g, int b, int a) {
    if (!g_ren || w <= 0 || h <= 0) return 0;
    SDL_SetRenderDrawColor(g_ren, (Uint8)r, (Uint8)g, (Uint8)b, (Uint8)a);
    for (int i = 0; i < thickness && 2 * i < w && 2 * i < h; i++) {
        SDL_Rect rc = { x + i, y + i, w - 2 * i, h - 2 * i };
        SDL_RenderDrawRect(g_ren, &rc);
    }
    return 0;
}

int scar_sdl_line(int x1, int y1, int x2, int y2, int r, int g, int b, int a) {
    if (!g_ren) return 0;
    SDL_SetRenderDrawColor(g_ren, (Uint8)r, (Uint8)g, (Uint8)b, (Uint8)a);
    SDL_RenderDrawLine(g_ren, x1, y1, x2, y2);
    return 0;
}

// A filled circle (for round cells, points of a chart).
int scar_sdl_circle(int cx, int cy, int radio, int r, int g, int b, int a) {
    if (!g_ren || radio <= 0) return 0;
    SDL_SetRenderDrawColor(g_ren, (Uint8)r, (Uint8)g, (Uint8)b, (Uint8)a);
    for (int dy = -radio; dy <= radio; dy++) {
        int dx = 0;
        while ((dx + 1) * (dx + 1) + dy * dy <= radio * radio) dx++;
        SDL_RenderDrawLine(g_ren, cx - dx, cy + dy, cx + dx, cy + dy);
    }
    return 0;
}

// What is drawn afterwards stays inside this rectangle (a list that
// scrolls). scar_sdl_no_clip() goes back to the whole window.
int scar_sdl_crop(int x, int y, int w, int h) {
    if (!g_ren) return 0;
    SDL_Rect rc = { x, y, w < 0 ? 0 : w, h < 0 ? 0 : h };
    SDL_RenderSetClipRect(g_ren, &rc);
    return 0;
}

int scar_sdl_no_clip(void) {
    if (g_ren) SDL_RenderSetClipRect(g_ren, NULL);
    return 0;
}

// ---- per-frame input ------------------------------------------------------
// scar_sdl_events() processes EVERYTHING that happened since the previous frame and leaves
// the state to be read during the frame: where the mouse is, whether its button was
// pressed or released in this frame, the wheel, which keys were pressed and
// what text was typed. That way a program asks "was there a click here?" without
// keeping count of the events.

static int g_rx = 0, g_ry = 0, g_r_down = 0, g_r_click = 0, g_r_released = 0, g_wheel = 0;
// How much the mouse moved in this frame (for first person
// looking): sum of the events' xrel/yrel, it also works with the cursor
// captured (scar_sdl_mouse_catch), where the absolute position does not change.
static int g_dx = 0, g_dy = 0;
static unsigned char g_pressed[SDL_NUM_SCANCODES];
static char g_written[512];

static void add_written(const char *t) {
    size_t n = strlen(g_written), m = strlen(t);
    if (n + m < sizeof g_written) memcpy(g_written + n, t, m + 1);
}

// Input script (SCAR_SDL_SCRIPT=file), to test an interface with
// nobody using it: each line is "FRAME action ...", and the action happens in
// that frame (the number of scar_sdl_present() done before). Actions:
//   move X Y         the mouse goes to (X, Y)
//   click X Y        goes to (X, Y), presses and releases the button in that frame
//   right_click X Y  the same, with the right button
//   press X Y        goes to (X, Y) and presses (without releasing: for dragging)
//   release          releases the button
//   type TEXT        what follows the space (up to the end of the line, with
//                    its spaces) was typed
//   key N            the key with scancode N was pressed (Enter=40, Backspace=42,
//                    Tab=43, Esc=41, arrows: right=79 left=80 down=81 up=82)
//   wheel N          the wheel moved N (positive = up)
//   look DX DY       the mouse moved DX, DY in this frame (scar_sdl_mouse_dx/dy)
//   size W H         the window becomes W x H (as if the person
//                    enlarged or shrank it by its border)
//   down N           the script keeps the key with scancode N pressed (scar_sdl_key_down sees it)
//   up N             and releases it
//   mods N           the modifier keys N stay pressed (1 Shift, 2 Ctrl, 4 Alt, added up)
//                    until another `mods`; with `mods 0` they are released
//   close            closing the window was requested
// Empty lines and the ones starting with '#' do not count. An unknown action is reported.
#define SCAR_MAX_SCRIPT 512
static struct { long frame; char action[16]; int a, b; char utf8[128]; } g_script[SCAR_MAX_SCRIPT];
static int g_n_script = 0;
static int g_mods_script = 0;  // modifiers the script keeps pressed

static void load_script(const char *path) {
    FILE *f = fopen(path, "r");
    g_n_script = 0;
    if (!f) { fprintf(stderr, SCAR_TR("scar_sdl: could not open the script %s\n", "scar_sdl: no se pudo abrir el guion %s\n"), path); return; }
    char line[256];
    while (fgets(line, sizeof line, f) && g_n_script < SCAR_MAX_SCRIPT) {
        line[strcspn(line, "\r\n")] = 0;
        char *p = line;
        while (*p == ' ' || *p == '\t') p++;
        if (!*p || *p == '#') continue;
        long frame; char action[16]; int used = 0;
        if (sscanf(p, "%ld %15s%n", &frame, action, &used) < 2) {
            fprintf(stderr, SCAR_TR("scar_sdl: badly written script line: %s\n", "scar_sdl: línea de guion mal escrita: %s\n"), line);
            continue;
        }
        g_script[g_n_script].frame = frame;
        snprintf(g_script[g_n_script].action, sizeof g_script[g_n_script].action, "%s", action);
        g_script[g_n_script].a = g_script[g_n_script].b = 0;
        g_script[g_n_script].utf8[0] = 0;
        if (p[used] == ' ') used++;  // a single space separates: the rest is the text, as is
        if (strcmp(action, "type") == 0)
            snprintf(g_script[g_n_script].utf8, sizeof g_script[g_n_script].utf8, "%s", p + used);
        else
            sscanf(p + used, "%d %d", &g_script[g_n_script].a, &g_script[g_n_script].b);
        g_n_script++;
    }
    fclose(f);
}

static int g_btn_down[4], g_btn_clicked[4], g_btn_released[4];   // per button: 1, 2, 3

static int apply_script(void) {  // returns 1 if the script asks to close
    int shut_down = 0;
    for (int i = 0; i < g_n_script; i++) {
        if (g_script[i].frame != g_frames) continue;
        const char *ac = g_script[i].action;
        if (!strcmp(ac, "move") || !strcmp(ac, "click") || !strcmp(ac, "press") || !strcmp(ac, "right_click")) {
            g_rx = g_script[i].a; g_ry = g_script[i].b;
        }
        if (!strcmp(ac, "click")) { g_r_click = 1; g_r_released = 1; g_r_down = 0; g_btn_clicked[1] = g_btn_released[1] = 1; g_btn_down[1] = 0; }
        else if (!strcmp(ac, "press")) { g_r_click = 1; g_r_down = 1; g_btn_clicked[1] = g_btn_down[1] = 1; }
        else if (!strcmp(ac, "release")) { g_r_released = 1; g_r_down = 0; g_btn_released[1] = 1; g_btn_down[1] = 0; }
        else if (!strcmp(ac, "right_click")) { g_btn_clicked[3] = g_btn_released[3] = 1; }
        else if (!strcmp(ac, "type")) add_written(g_script[i].utf8);
        else if (!strcmp(ac, "key")) {
            if (g_script[i].a >= 0 && g_script[i].a < SDL_NUM_SCANCODES) g_pressed[g_script[i].a] = 1;
        }
        else if (!strcmp(ac, "down")) {      // the script keeps key `a` pressed
            if (g_script[i].a >= 0 && g_script[i].a < SDL_NUM_SCANCODES) g_down_script[g_script[i].a] = 1;
        }
        else if (!strcmp(ac, "up")) {     // and releases it
            if (g_script[i].a >= 0 && g_script[i].a < SDL_NUM_SCANCODES) g_down_script[g_script[i].a] = 0;
        }
        else if (!strcmp(ac, "wheel")) g_wheel += g_script[i].a;
        else if (!strcmp(ac, "look")) { g_dx += g_script[i].a; g_dy += g_script[i].b; }
        else if (!strcmp(ac, "mods")) g_mods_script = g_script[i].a;
        else if (!strcmp(ac, "size")) {
            if (g_win && g_script[i].a > 0 && g_script[i].b > 0) SDL_SetWindowSize(g_win, g_script[i].a, g_script[i].b);
        }
        else if (!strcmp(ac, "close")) shut_down = 1;
        else if (strcmp(ac, "move") != 0)
            fprintf(stderr, SCAR_TR("scar_sdl: unknown script action: %s\n", "scar_sdl: acción de guion desconocida: %s\n"), ac);
    }
    return shut_down;
}

// scar_sdl_events() -> i32: 0 if nothing that closes happened; 2 if the person asked to close the window
// (the X, or the script's "close" action: the program can still ask whether to save); 1 if
// SCAR_SDL_MAX_FRAMES was reached (a forced close: there is nobody to ask). It is called once at the
// start of each frame.
int scar_sdl_events(void) {
    g_r_click = g_r_released = 0;
    memset(g_btn_clicked, 0, sizeof g_btn_clicked);
    memset(g_btn_released, 0, sizeof g_btn_released);
    g_wheel = 0;
    g_dx = g_dy = 0;
    memset(g_pressed, 0, sizeof g_pressed);
    g_written[0] = 0;
    int shut_down = 0;
    SDL_Event e;
    while (SDL_PollEvent(&e)) {
        switch (e.type) {
        case SDL_QUIT: shut_down = 2; break;
        case SDL_MOUSEMOTION:
            g_rx = e.motion.x; g_ry = e.motion.y;
            g_dx += e.motion.xrel; g_dy += e.motion.yrel;
            break;
        case SDL_MOUSEBUTTONDOWN:
            if (e.button.button >= 1 && e.button.button <= 3) {
                g_rx = e.button.x; g_ry = e.button.y;
                g_btn_clicked[e.button.button] = 1; g_btn_down[e.button.button] = 1;
            }
            if (e.button.button == SDL_BUTTON_LEFT) {
                g_rx = e.button.x; g_ry = e.button.y; g_r_click = 1; g_r_down = 1;
            }
            break;
        case SDL_MOUSEBUTTONUP:
            if (e.button.button >= 1 && e.button.button <= 3) {
                g_rx = e.button.x; g_ry = e.button.y;
                g_btn_released[e.button.button] = 1; g_btn_down[e.button.button] = 0;
            }
            if (e.button.button == SDL_BUTTON_LEFT) {
                g_rx = e.button.x; g_ry = e.button.y; g_r_released = 1; g_r_down = 0;
            }
            break;
        case SDL_MOUSEWHEEL: g_wheel += e.wheel.y; break;
        case SDL_KEYDOWN:
            if (e.key.keysym.scancode < SDL_NUM_SCANCODES) g_pressed[e.key.keysym.scancode] = 1;
            break;
        case SDL_TEXTINPUT: add_written(e.text.text); break;
        default: break;
        }
    }
    if (apply_script()) shut_down = 2;
    if (reached_limit()) shut_down = 1;
    return shut_down;
}

// The three mouse buttons: b is 1 the left one, 2 the middle one and 3 the right one.
// scar_sdl_button_down(b): it is pressed; _clicked(b): it was pressed in this frame;
// _released(b): it was released in this frame.
int scar_sdl_button_down(int b) { return b >= 1 && b <= 3 ? g_btn_down[b] : 0; }
int scar_sdl_button_clicked(int b) { return b >= 1 && b <= 3 ? g_btn_clicked[b] : 0; }
int scar_sdl_button_released(int b) { return b >= 1 && b <= 3 ? g_btn_released[b] : 0; }

// scar_sdl_confine(on) -> i32: with 1 the cursor does not leave the window (to move a
// camera with the borders); with 0 it is free.
int scar_sdl_confine(int on) {
    if (!g_win) return 1;
    SDL_SetWindowGrab(g_win, on ? SDL_TRUE : SDL_FALSE);
    return 0;
}

int scar_sdl_pointer_x(void) { return g_rx; }
int scar_sdl_pointer_y(void) { return g_ry; }
int scar_sdl_mouse_down(void) { return g_r_down; }      // the button is pressed
int scar_sdl_mouse_click(void) { return g_r_click; }        // it was pressed in this frame
int scar_sdl_mouse_released(void) { return g_r_released; }  // it was released in this frame
int scar_sdl_wheel(void) { return g_wheel; }
int scar_sdl_mouse_dx(void) { return g_dx; }              // how much it moved in this frame
int scar_sdl_mouse_dy(void) { return g_dy; }
// scar_sdl_mouse_catch(1): the cursor is hidden and captured in the window, and the
// mouse only reports relative movement (scar_sdl_mouse_dx/dy), as in a first person
// game; scar_sdl_mouse_catch(0) releases it. Returns 0 if it worked.
int scar_sdl_mouse_catch(int si) {
    return SDL_SetRelativeMouseMode(si ? SDL_TRUE : SDL_FALSE);
}

// ---- manual and robust mouse-look (works where the "raw" relative mode fails) ---
// SDL's relative mode is unreliable on WSLg / remote desktops: either the cursor
// stops at the border (xrel stops arriving) or the recentering by warp adds a
// residual delta and the view turns by itself. This path does not use relative mode: it hides the cursor,
// confines the window and centers the pointer; each frame scar_sdl_look_dx() returns
// the X offset from the center and recenters. If the mouse does not move,
// the delta is 0: there is no spurious turning.
//
// scar_sdl_look_on(on) -> i32: 1 enables (hides cursor, confines, centers); 0 releases.
int scar_sdl_look_on(int si) {
    if (!g_win) return 1;
    SDL_ShowCursor(si ? SDL_DISABLE : SDL_ENABLE);
    SDL_SetWindowGrab(g_win, si ? SDL_TRUE : SDL_FALSE);
    if (si) {
        int w = 0, h = 0;
        SDL_GetWindowSize(g_win, &w, &h);
        SDL_WarpMouseInWindow(g_win, w / 2, h / 2);
    }
    return 0;
}

// scar_sdl_look_dx() -> i32: pixels the cursor moved in X from the center of
// the window in this frame; it also recenters it. (With scar_sdl_look_on(1) active.)
static int g_look_dy = 0;
int scar_sdl_look_dx(void) {
    if (!g_win) return 0;
    int w = 0, h = 0;
    SDL_GetWindowSize(g_win, &w, &h);
    int mx = 0, my = 0;
    SDL_GetMouseState(&mx, &my);
    int dx = mx - w / 2;
    g_look_dy = my - h / 2;
    SDL_WarpMouseInWindow(g_win, w / 2, h / 2);
    return dx;
}

// scar_sdl_look_dy() -> i32: the same in Y (negative = up), measured in the
// last call to scar_sdl_look_dx(), which is the one that recenters: it is called after it.
int scar_sdl_look_dy(void) {
    int dy = g_look_dy;
    g_look_dy = 0;
    return dy;
}
int scar_sdl_key(int scancode) {                        // it was pressed in this frame
    return (scancode >= 0 && scancode < SDL_NUM_SCANCODES) ? g_pressed[scancode] : 0;
}
const char *scar_sdl_written(void) { return g_written; }  // text typed in this frame

// scar_sdl_mods() -> i32: the modifier keys pressed now, added up: 1 Shift, 2 Ctrl, 4 Alt
// (for Shift+arrow, Ctrl+C...). With a script, the ones the script keeps pressed are added (`mods N`).
int scar_sdl_mods(void) {
    int m = SDL_GetModState(), r = g_mods_script;
    if (m & KMOD_SHIFT) r |= 1;
    if (m & KMOD_CTRL) r |= 2;
    if (m & KMOD_ALT) r |= 4;
    return r;
}

// scar_sdl_clipboard() -> str: the text of the system clipboard ("" if there is none).
const char *scar_sdl_clipboard(void) {
    static char *buf = NULL;
    if (buf) SDL_free(buf);
    buf = SDL_GetClipboardText();
    return buf ? buf : "";
}

// scar_sdl_copy(text) -> i32: leaves `text` in the system clipboard (0 if it worked).
int scar_sdl_copy(const char *t) {
    return SDL_SetClipboardText(t ? t : "") == 0 ? 0 : 1;
}

// ---- window without a handle --------------------------------------------
// The graphics library (lib/gui.scar) does not keep the window's handle: there is
// a single live one at a time (see above), so opening and closing are two calls.

// scar_sdl_open(width, height, title) -> i32: 0 if the window was left open.
// The window can be enlarged and shrunk by its border: the
// library asks every frame how big it is (scar_sdl_width / scar_sdl_height).
int scar_sdl_open(int width, int height, const char *title) {
    if (scar_sdl_init() != 0) return 1;
    if (!scar_sdl_create_window(width, height)) { SDL_Quit(); return 1; }
    scar_sdl_title(title);
    SDL_SetWindowResizable(g_win, SDL_TRUE);
    SDL_SetWindowMinimumSize(g_win, 320, 240);
    return 0;
}

// scar_sdl_width() / scar_sdl_height() -> i32: the current size of the drawing
// area, in pixels (it changes if the person enlarges the window).
int scar_sdl_width(void) {
    int w = 0, h = 0;
    if (!g_ren || SDL_GetRendererOutputSize(g_ren, &w, &h) != 0) return 0;
    return w;
}

int scar_sdl_height(void) {
    int w = 0, h = 0;
    if (!g_ren || SDL_GetRendererOutputSize(g_ren, &w, &h) != 0) return 0;
    return h;
}

// scar_sdl_fullscreen(on) -> i32: with 1 the window takes the whole screen (without changing the
// monitor's resolution, so it goes in and out instantly); with 0 it is a window again. 0 if it
// worked. The new size is read as always with scar_sdl_width/alto.
int scar_sdl_fullscreen(int si) {
    if (!g_win) return 1;
    return SDL_SetWindowFullscreen(g_win, si ? SDL_WINDOW_FULLSCREEN_DESKTOP : 0) == 0 ? 0 : 1;
}

// ---- choosing the screen -----------------------------------------------------
// The modes of the monitor the window is on: scar_sdl_mode(i, 0) is the width, 1 the
// height and 2 the hertz. With i = -1, the one of the desktop. 0 if it is not known.
static int current_display(void) {
    int d = g_win ? SDL_GetWindowDisplayIndex(g_win) : 0;
    return d < 0 ? 0 : d;
}

int scar_sdl_mode_count(void) {
    int n = SDL_GetNumDisplayModes(current_display());
    return n < 0 ? 0 : n;
}

int scar_sdl_mode(int i, int what) {
    SDL_DisplayMode m;
    if ((i < 0 ? SDL_GetDesktopDisplayMode(current_display(), &m) : SDL_GetDisplayMode(current_display(), i, &m)) != 0) return 0;
    return what == 0 ? m.w : what == 1 ? m.h : m.refresh_rate;
}

// scar_sdl_set_screen(full, w, h, hz) -> i32: with full = 0, a window of w x h. With
// full = 1 and w = 0, full screen without touching the monitor; with w, h and hz, the monitor
// goes to the closest mode. Returns the hertz it ended up with (0: not known), or -1 if
// it could not.
int scar_sdl_set_screen(int full, int w, int h, int hz) {
    if (!g_win) return -1;
    SDL_DisplayMode m;
    if (full && w > 0) {
        SDL_DisplayMode want = { 0, w, h, hz, NULL };
        if (!SDL_GetClosestDisplayMode(current_display(), &want, &m) || m.w != w || m.h != h) return -1;
        SDL_SetWindowFullscreen(g_win, 0);
        if (SDL_SetWindowDisplayMode(g_win, &m) != 0) return -1;
        if (SDL_SetWindowFullscreen(g_win, SDL_WINDOW_FULLSCREEN) != 0) return -1;
    } else if (full) {
        if (SDL_SetWindowFullscreen(g_win, SDL_WINDOW_FULLSCREEN_DESKTOP) != 0) return -1;
    } else {
        SDL_SetWindowFullscreen(g_win, 0);
        SDL_SetWindowSize(g_win, w, h);
        SDL_SetWindowPosition(g_win, SDL_WINDOWPOS_CENTERED, SDL_WINDOWPOS_CENTERED);
    }
    if (SDL_GetCurrentDisplayMode(current_display(), &m) != 0) return 0;
    return m.refresh_rate;
}

// scar_sdl_set_vsync(on) -> i32: each frame waits for the monitor, or not. 1 if it ended up waiting.
int scar_sdl_set_vsync(int on) {
    if (!g_ren) return 0;
#if SDL_VERSION_ATLEAST(2, 0, 18)
    SDL_RenderSetVSync(g_ren, on ? 1 : 0);
#endif
    SDL_RendererInfo info;
    if (SDL_GetRendererInfo(g_ren, &info) != 0) return 0;
    return (info.flags & SDL_RENDERER_PRESENTVSYNC) && (info.flags & SDL_RENDERER_ACCELERATED) ? 1 : 0;
}

// scar_sdl_close() -> i32: closes the window and SDL.
int scar_sdl_close(void) {
    scar_sdl_destroy_window(g_win);
    release_audio();
    SDL_Quit();
    return 0;
}

// ---- SCAR pixels ---------------------------------------------------------
// scar_sdl_pixels(data, n, width, height, x, y, scale) -> i32: draws a
// buffer of width x height ARGB pixels (one int32 per pixel, 0xAARRGGBB, row by
// row: the Vec<i32> of a lib/canvas) with its corner at (x, y), each pixel
// as a scale x scale square, blended by its alpha. In SCAR the Vec is
// a single parameter (`data: Vec<i32>`): it arrives as pointer + length, borrowed
// for the duration of the call. It uses a texture kept between frames and rebuilt
// if the size changes. 0 if it drew; 1 if the buffer is smaller than width x
// height, or there is no window.
int scar_sdl_pixels(const int32_t *data, int64_t n, int width, int height, int x, int y, int scale) {
    if (!g_ren || width <= 0 || height <= 0 || n < (int64_t)width * (int64_t)height) return 1;
    if (scale < 1) scale = 1;
    if (!g_tex_px || g_tex_w != width || g_tex_h != height) {
        if (g_tex_px) SDL_DestroyTexture(g_tex_px);
        g_tex_px = SDL_CreateTexture(g_ren, SDL_PIXELFORMAT_ARGB8888, SDL_TEXTUREACCESS_STREAMING, width, height);
        if (!g_tex_px) return 1;
        SDL_SetTextureBlendMode(g_tex_px, getenv("SCAR_SDL_NOBLEND") ? SDL_BLENDMODE_NONE : SDL_BLENDMODE_BLEND);
        g_tex_w = width;
        g_tex_h = height;
    }
    if (SDL_UpdateTexture(g_tex_px, NULL, data, width * 4) != 0) return 1;
    SDL_Rect dst = { x, y, width * scale, height * scale };
    return SDL_RenderCopy(g_ren, g_tex_px, NULL, &dst) == 0 ? 0 : 1;
}

// scar_sdl_pixels_fitted(data, n, width, height, x, y, w, h) -> i32: like scar_sdl_pixels, but
// the buffer is stretched to w x h window pixels (any size, not only integer multiples):
// so a game fills the window or the full screen without being cut. Enlarging shows
// sharp pixels; shrinking, smoothed. 0 if it drew.
int scar_sdl_pixels_fitted(const int32_t *data, int64_t n, int width, int height, int x, int y, int w, int h) {
    if (!g_ren || width <= 0 || height <= 0 || w <= 0 || h <= 0 || n < (int64_t)width * (int64_t)height) return 1;
    if (!g_tex_px || g_tex_w != width || g_tex_h != height) {
        if (g_tex_px) SDL_DestroyTexture(g_tex_px);
        g_tex_px = SDL_CreateTexture(g_ren, SDL_PIXELFORMAT_ARGB8888, SDL_TEXTUREACCESS_STREAMING, width, height);
        if (!g_tex_px) return 1;
        SDL_SetTextureBlendMode(g_tex_px, getenv("SCAR_SDL_NOBLEND") ? SDL_BLENDMODE_NONE : SDL_BLENDMODE_BLEND);
        g_tex_w = width;
        g_tex_h = height;
    }
#if SDL_VERSION_ATLEAST(2, 0, 12)
    SDL_SetTextureScaleMode(g_tex_px, (w >= width && h >= height) ? SDL_ScaleModeNearest : SDL_ScaleModeLinear);
#endif
    if (SDL_UpdateTexture(g_tex_px, NULL, data, width * 4) != 0) return 1;
    SDL_Rect dst = { x, y, w, h };
    return SDL_RenderCopy(g_ren, g_tex_px, NULL, &dst) == 0 ? 0 : 1;
}

// scar_sdl_pixels_smooth(data, n, width, height, x, y, w, h) -> i32: like
// scar_sdl_pixels_fitted, but without uneven steps when the size is not an exact
// multiple: it enlarges to a multiple with sharp pixels and shrinks from there, smoothing.
int scar_sdl_pixels_smooth(const int32_t *data, int64_t n, int width, int height, int x, int y, int w, int h) {
    if (scar_sdl_pixels_fitted(data, n, width, height, x, y, w, h) != 0) return 1;
#if SDL_VERSION_ATLEAST(2, 0, 12)
    int k = (w + width - 1) / width;
    if (k < 2) k = 2;
    if (k > 4) k = 4;
    // without a graphics card the processor would do this, and there is not enough time
    SDL_RendererInfo info;
    if (SDL_GetRendererInfo(g_ren, &info) != 0 || !(info.flags & SDL_RENDERER_ACCELERATED) || !SDL_RenderTargetSupported(g_ren)) return 0;
    if (!g_tex_big || g_big_w != width * k || g_big_h != height * k) {
        if (g_tex_big) SDL_DestroyTexture(g_tex_big);
        g_tex_big = SDL_CreateTexture(g_ren, SDL_PIXELFORMAT_ARGB8888, SDL_TEXTUREACCESS_TARGET, width * k, height * k);
        if (!g_tex_big) return 0;
        g_big_w = width * k;
        g_big_h = height * k;
    }
    SDL_SetTextureScaleMode(g_tex_px, SDL_ScaleModeNearest);
    if (SDL_SetRenderTarget(g_ren, g_tex_big) != 0) return 0;
    SDL_RenderCopy(g_ren, g_tex_px, NULL, NULL);
    SDL_SetRenderTarget(g_ren, NULL);
    SDL_SetTextureScaleMode(g_tex_big, SDL_ScaleModeLinear);
    SDL_Rect dst = { x, y, w, h };
    SDL_RenderCopy(g_ren, g_tex_big, NULL, &dst);
#endif
    return 0;
}

// ---- SCAR sound ----------------------------------------------------------
// scar_sdl_play(samples, n, channels, rate) -> i32: queues n f64 samples
// between -1 and 1 for the speaker (the channels interleaved: the Vec<f64>
// of an audio.Sound) and returns right away; they play while the program goes on.
// It opens the speaker the first time (and again if the channels or the
// rate change). 0 if it was queued; 1 if there is no speaker (no SDL audio, or on
// a machine without sound).
int scar_sdl_play(const double *m, int64_t n, int n_channels, int rate) {
    static int no_speaker = 0;   // if it could not be opened once, it does not insist
    if (n_channels < 1 || n_channels > 8 || rate < 1000 || n < 0 || no_speaker) return 1;
    if (!SDL_WasInit(SDL_INIT_AUDIO) && SDL_InitSubSystem(SDL_INIT_AUDIO) != 0) { no_speaker = 1; return 1; }
    if (g_audio == 0 || g_audio_channels != n_channels || g_audio_rate != rate) {
        if (g_audio != 0) SDL_CloseAudioDevice(g_audio);
        SDL_AudioSpec wanted;
        SDL_zero(wanted);
        wanted.freq = rate;
        wanted.format = AUDIO_F32SYS;
        wanted.channels = (Uint8)n_channels;
        wanted.samples = 1024;   // short buffer: less latency (it matters for the piano)
        g_audio = SDL_OpenAudioDevice(NULL, 0, &wanted, NULL, 0);
        if (g_audio == 0) { no_speaker = 1; return 1; }
        g_audio_channels = n_channels;
        g_audio_rate = rate;
        SDL_PauseAudioDevice(g_audio, 0);
    }
    float buf[4096];
    int64_t i = 0;
    while (i < n) {
        int k = 0;
        for (; k < 4096 && i < n; k++, i++) {
            double x = m[i];
            buf[k] = (float)(x > 1.0 ? 1.0 : (x < -1.0 ? -1.0 : x));
        }
        if (SDL_QueueAudio(g_audio, buf, (Uint32)(k * sizeof(float))) != 0) return 1;
    }
    return 0;
}

// scar_sdl_sounding() -> i32: how many samples are left to play (0 if it already
// ended, or if there is no speaker).
int scar_sdl_sounding(void) {
    if (g_audio == 0) return 0;
    return (int)(SDL_GetQueuedAudioSize(g_audio) / sizeof(float));
}

// scar_sdl_mute() -> i32: cuts what is playing and empties the queue.
int scar_sdl_mute(void) {
    if (g_audio != 0) SDL_ClearQueuedAudio(g_audio);
    return 0;
}
