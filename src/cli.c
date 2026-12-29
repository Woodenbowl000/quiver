// quiver-cli: command-line front end for the engine, also used by the benchmarks.
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <wchar.h>
#include "engine.h"

static qv_job *g_job;

static BOOL WINAPI on_ctrl(DWORD type) {
    if (g_job && (type == CTRL_C_EVENT || type == CTRL_BREAK_EVENT)) { qv_pause(g_job); return TRUE; }
    return FALSE;
}

static void human(double v, char *out) {
    const char *u[] = {"B", "KB", "MB", "GB", "TB"};
    int i = 0;
    while (v >= 1000 && i < 4) v /= 1000, i++;
    sprintf(out, i ? "%.2f %s" : "%.0f %s", v, u[i]);
}

static int64_t parse_size(const wchar_t *s) {
    wchar_t *e;
    double v = wcstod(s, &e);
    switch (*e) {
    case 'k': case 'K': v *= 1e3; break;
    case 'm': case 'M': v *= 1e6; break;
    case 'g': case 'G': v *= 1e9; break;
    }
    return (int64_t)v;
}

static void usage(FILE *stream) {
    fputs("usage: quiver-cli URL [options]\n"
          "  -h, --help    show this help and exit\n"
          "  -d DIR        save into DIR (default: current folder)\n"
          "  -o NAME       file name (default: from the server)\n"
          "  -n N          connections to start with (default 8)\n"
          "  -N N          most connections the tuner may use (default 16; -N = -n fixes the count)\n"
          "  -l RATE       speed limit, e.g. 2M (bytes/s)\n"
          "  -r URL        Referer\n"
          "  -c COOKIE     Cookie header value\n"
          "  -H 'K: V'     extra header (repeatable)\n"
          "  -q            no progress line\n"
          "  --json        print a JSON summary line at the end\n"
          "Ctrl+C pauses; run the same command again to resume.\n", stream);
}

int wmain(int argc, wchar_t **argv) {
    qv_opts o = {0};
    int quiet = 0, json = 0, help = 0;
    wchar_t headers[8192] = L"";
    for (int i = 1; i < argc; i++) {
        wchar_t *a = argv[i];
        int more = i + 1 < argc;
        if (!wcscmp(a, L"-d") && more) o.out_dir = argv[++i];
        else if (!wcscmp(a, L"-o") && more) o.out_name = argv[++i];
        else if (!wcscmp(a, L"-n") && more) o.conns = _wtoi(argv[++i]);
        else if (!wcscmp(a, L"-N") && more) o.max_conns = _wtoi(argv[++i]);
        else if (!wcscmp(a, L"-l") && more) o.speed_limit = parse_size(argv[++i]);
        else if (!wcscmp(a, L"-r") && more) o.referer = argv[++i];
        else if (!wcscmp(a, L"-c") && more) o.cookie = argv[++i];
        else if (!wcscmp(a, L"-H") && more) { wcscat(headers, argv[++i]); wcscat(headers, L"\r\n"); }
        else if (!wcscmp(a, L"-q")) quiet = 1;
        else if (!wcscmp(a, L"--json")) json = 1;
        else if (!wcscmp(a, L"-h") || !wcscmp(a, L"--help")) help = 1;
        else if (a[0] == L'-') { usage(stderr); return 2; }
        else o.url = a;
    }
    if (help) { usage(stdout); return 0; }
    if (!o.url) { usage(stderr); return 2; }
    if (headers[0]) o.headers = headers;
    if (o.conns > 0 && o.max_conns == 0) o.max_conns = o.conns > 16 ? o.conns : 16;

    g_job = qv_start(&o);
    SetConsoleCtrlHandler(on_ctrl, TRUE);
    qv_stats s;
    while (!qv_wait(g_job, 250)) {
        if (quiet) continue;
        qv_get(g_job, &s, NULL, 0);
        char done[32], tot[32], spd[32];
        human((double)s.done, done);
        human((double)s.total, tot);
        human(s.speed, spd);
        if (s.total > 0) {
            double eta = s.speed > 0 ? (double)(s.total - s.done) / s.speed : 0;
            fprintf(stderr, "\r%5.1f%%  %s / %s  %s/s  conns %d/%d  eta %.0fs     ",
                    100.0 * (double)s.done / (double)s.total, done, tot, spd, s.conns_active, s.conns_target, eta);
        } else fprintf(stderr, "\r%s  %s/s  connecting...     ", done, spd);
    }
    qv_get(g_job, &s, NULL, 0);
    if (!quiet) fputc('\n', stderr);
    char done[32], avg[32];
    human((double)s.done, done);
    human(s.elapsed > 0 ? (double)s.done / s.elapsed : 0, avg);
    if (s.state == QV_DONE)
        fprintf(stderr, "done: %ls  %s in %.2fs (%s/s)%s\n", s.path, done, s.elapsed, avg,
                s.resumed ? "  [resumed]" : "");
    else if (s.state == QV_PAUSED)
        fprintf(stderr, "paused at %s; run again to resume\n", done);
    else fprintf(stderr, "failed: %ls\n", s.error);
    if (json)
        printf("{\"state\":%d,\"bytes\":%lld,\"seconds\":%.3f,\"ttfb\":%.3f,\"conns\":%d,\"steals\":%d,"
               "\"restarts\":%d,\"takeovers\":%d,\"resumed\":%d}\n",
               s.state, (long long)s.done, s.elapsed, s.ttfb, s.conns_target, s.steals, s.restarts, s.takeovers, s.resumed);
    int rc = s.state == QV_DONE ? 0 : s.state == QV_PAUSED ? 3 : 1;
    qv_free(g_job);
    return rc;
}
