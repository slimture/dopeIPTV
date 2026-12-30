//! The library through the header file, from a program in C as in dopeIPTV's position:
//! channel changes, errors, pause and seeking, and never two connections.
#![cfg(feature = "prov")]
use std::process::Command;

mod common;
#[path = "common/server.rs"]
mod server;
use common::{Temp, ffmpeg, ffprobe, library};
use server::{Server, live, respond};
use std::io::Write;

const PROGRAM: &str = r##"
#include "dopeplayer.h"
#include <assert.h>
#include <math.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <pthread.h>

static int32_t hdr(dope_player *p) { dope_media m; dope_get_media(p, &m); return m.hdr; }
/* The picture in numbers: bits, sampling, matrix, primaries, transfer and range. */
static int is_picture(dope_player *p, int depth, int sampling, int matrix, int primaries, int transfer, int range) {
    dope_info i;
    dope_get_info(p, &i, sizeof i);
    printf("%d %d %d %d %d %d\n", i.depth, i.sampling, i.matrix, i.primaries, i.transfer, i.range);
    return i.depth == depth && i.sampling == sampling && i.matrix == matrix && i.primaries == primaries && i.transfer == transfer && i.range == range;
}
static dope_state state(dope_player *p) { dope_state s; dope_get_state(p, &s); return s; }

static void *late(void *p) {
    static const uint8_t white[16] = {255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255, 255};
    usleep(100000);
    assert(dope_overlay(p, 3, 10, 10, 2, 2, 8, white) == 0);
    return NULL;
}
/* An overlay from another thread wakes the one that waits. */
static void woken(dope_player *p) {
    pthread_t thread;
    struct timespec a, b;
    while (dope_wait_frame(p, 60)) {}
    clock_gettime(CLOCK_MONOTONIC, &a);
    assert(pthread_create(&thread, NULL, late, p) == 0);
    assert(dope_wait_frame(p, 20000) == 1);
    clock_gettime(CLOCK_MONOTONIC, &b);
    assert(b.tv_sec - a.tv_sec < 10 && pthread_join(thread, NULL) == 0);
    assert(dope_wait_frame(p, 30) == 0);
    assert(dope_overlay(p, 3, 0, 0, 0, 0, 0, NULL) == 0 && dope_wait_frame(p, 0) == 1);
    assert(dope_overlay(p, 3, 0, 0, 0, 0, 0, NULL) == 0 && dope_wait_frame(p, 0) == 0);
    assert(dope_overlay(p, 3, 0, 0, 2, 2, 7, (const uint8_t *)"") == -1);
}

/* Plays until count pictures have been shown, and gives the last one. */
static dope_frame play(dope_player *p, int count) {
    dope_frame f, last;
    int wait, shown = 0;
    memset(&last, 0, sizeof last);
    for (int n = 0; n < 5000 && shown < count && !state(p).ended; n++) {
        if (dope_next_frame(p, &f, &wait) == 1) { last = f; shown++; }
        usleep(wait * 1000);
    }
    char text[200];
    dope_error(p, text, sizeof text);
    if (shown < count) fprintf(stderr, "%d av %d bilder: %s\n", shown, count, text);
    assert(shown == count);
    return last;
}

int main(int argc, char **argv) {
    (void)argc;
    char text[200], small[8];
    int wait;
    dope_frame f;
    assert(dope_api() == DOPE_API);
    dope_player *p = dope_new("finnsinte");
    assert(p && state(p).open == 0 && state(p).position < 0 && dope_next_frame(p, &f, &wait) == 0 && wait > 0);
    assert(dope_set(p, "header:X-Prov", "ja") == 0 && dope_set(p, "user-agent", "prov/1") == 0);
    assert(dope_set(p, "proxy", "http://a:b@127.0.0.1:9") == 0 && dope_set(p, "proxy", "socks5://a:1") == -1 && dope_set(p, "proxy", "") == 0);
    assert(dope_set(p, "tls-ca-file", "/finns/inte") == -1 && dope_set(p, "tls-verify", "no") == 0 && dope_set(p, "tls-verify", "yes") == 0);
    assert(dope_set(p, "clearkey", "00112233445566778899aabbccddeeff:00112233445566778899aabbccddeeff") == 0);
    assert(dope_set(p, "license", "given") == 0 && dope_set(p, "license", "no") == 0 && dope_set(p, "license", "ja") == -1);
    assert(dope_set(p, "license", "stream") == 0 && dope_set(p, "license", "") == 0);
    assert(dope_set(p, "widevine", "http://127.0.0.1:1/licens|X-Rad=ja") == 0 && dope_set(p, "widevine", "inte en adress") == -1 && dope_set(p, "widevine", "") == 0);
    assert(dope_protected_window(p, &hdr) == 1 && dope_protected_window(p, NULL) == 1 && dope_protected_window(NULL, NULL) == 0);
    assert(dope_set(p, "clearkey", "inte en nyckel") == -1 && dope_set(p, "clearkey", "https://a/b") == 0 && dope_set(p, "clearkey", "") == 0);
    assert(dope_set(p, "hwdec", "kanske") == -1 && dope_set(p, "hwdec", "no") == 0 && dope_set(p, "hwdec", "yes") == 0);
    assert(dope_set(p, "video-memory", "63") == -1 && dope_set(p, "video-memory", "x") == -1 && dope_set(p, "video-memory", "512") == 0 && dope_set(p, "video-memory", "") == 0);
    assert(dope_set(p, "okänd", "1") == -1 && dope_set(p, "max-bitrate", "x") == -1 && dope_set(p, NULL, "") == -1);
    assert(dope_set(p, "audio-output", "finnsinte") == 0 && dope_set(p, "audio-channels", "surround") == 0 && dope_set(p, "audio-channels", "9") == -1);
    assert(dope_set(p, "passthrough", "ac3, eac3,dts,dts-hd,truehd") == 0 && dope_set(p, "passthrough", "mp3") == -1 && dope_set(p, "passthrough", "") == 0);
    assert(dope_set(p, "loudness", "yes") == 0 && dope_set(p, "loudness", "x") == -1 && dope_set(p, "audio-compression", "") == 0);
    dope_output outputs[8];
    int found = dope_outputs(outputs, 8);
    for (int n = 0; n < found && n < 8; n++) assert(outputs[n].id[0] && outputs[n].name[0] && outputs[n].channels >= 0);
    assert(dope_outputs(NULL, 0) >= 0);
    assert(dope_font_folder("/finns/inte") == -1 && dope_font_folder(NULL) == 0);

    const char *names[] = {"speed", "audio-delay", "text-delay"}, *bad[] = {"5", "-11", "nan"};
    for (int n = 0; n < 3; n++) assert(dope_set(p, names[n], "0.5") == 0 && dope_set(p, names[n], bad[n]) == -1 && dope_set(p, names[n], "") == 0);
    const char *looks[][3] = {{"brightness", "-20", "101"}, {"gamma", "5.5", "x"}, {"aspect", "16:9", "16:0"}, {"aspect", "stretch", "-1"},
        {"text-size", "2", "9"}, {"text-position", "0", "101"}, {"text-color", "#ffe14d", "red"}, {"text-background", "#B3000000", "#12345"}, {"zoom", "fill", "0"}, {"crop", "0,0,360,288", "1,2,3"}, {"crop", "8,8,9,9", "0,0,0,5"}, {"rotate", "270", "45"}, {"text-forced", "yes", "1"}, {"deinterlace", "always", "ibland"}, {"deinterlace", "auto", "1"}, {"visualizer", "spectrum", "Bars"}, {"visualizer", "no", "yes"}, {"visualizer-color", "#ff8800", "orange"}, {"display-rate", "59.94", "9"}, {"display-rate", "0", "snabb"}, {"display-adapt", "yes", "ja"}, {"display-adapt", "", "1"},
        {"tone-mapping", "hable", "okänd"}, {"tone-mapping", "bt.2390", "Clip"}, {"target-peak", "400", "49"}, {"target-peak", "auto", "9999"},
        {"max-height", "720", "0"}, {"follow-schemes", "https, rtsp", "http//"}, {"max-height", "1080", "hög"}, {"reconnect", "no", "av"}, {"reconnect", "yes", "1"}, {"rtsp-transport", "tcp", "sctp"}, {"rtsp-transport", "udp", "yes"},
        {"sharpen", "1.5", "3.1"}, {"sharpen", "0", "-1"}, {"sharpen", "3", "mycket"}};
    for (unsigned n = 0; n < sizeof looks / sizeof looks[0]; n++) assert(dope_set(p, looks[n][0], looks[n][1]) == 0 && dope_set(p, looks[n][0], looks[n][2]) == -1 && dope_set(p, looks[n][0], "") == 0);
    size_t size = 7;
    assert(dope_step(p, 1) == -1 && dope_repeat(p, 1, 2) == -1 && dope_chapters(p, NULL, 0) == 0 && !dope_still(p, 1, &size) && size == 0);

    assert(dope_set(p, "timeshift", "x") == -1 && dope_set(p, "timeshift", "9000") == -1 && dope_set(p, "timeshift", "100") == 0 && dope_set(p, "timeshift", "") == 0);
    assert(dope_set(p, "timeshift-folder", "/finns/inte") == -1 && dope_set(p, "timeshift-folder", "/tmp") == 0 && dope_set(p, "timeshift", "90000") == 0 && dope_set(p, "timeshift-folder", "") == 0);
    assert(dope_set(p, "timeshift", "") == 0 && dope_set(p, "timeshift-minutes", "0") == -1 && dope_set(p, "timeshift-minutes", "90") == 0 && dope_set(p, "timeshift-minutes", "") == 0);
    assert(dope_get_buffer(p, NULL, NULL) == 0);
    assert(dope_set(p, "rtsp-transport", "udp") == 0 && dope_set(p, "rtsp-transport", "x") == -1 && dope_set(p, "rtsp-transport", "") == 0);
    assert(dope_set(p, "start", "x") == -1 && dope_set(p, "start", "-1") == -1 && dope_set(p, "start", "90.5") == 0 && dope_set(p, "start", "") == 0);
    assert(dope_set(p, "relay", "yes") == 0 && dope_set(p, "relay", "x") == -1 && dope_set(p, "relay", "") == 0);
    assert(dope_set(p, "relay-reason", "8") == 0 && dope_set(p, "relay-reason", "77") == -1 && dope_set(p, "relay-reason", "0") == 0);
    assert(dope_set(p, "max-behind", "31") == -1 && dope_set(p, "max-behind", "10") == 0 && dope_set(p, "max-behind", "") == 0);
    assert(dope_record(p, NULL) == 0 && dope_record(p, "/finns/inte") == -1 && dope_recorded(p) == -1);

    /* Channels back and forth. */
    for (int n = 0; n < 6; n++) {
        assert(dope_open(p, argv[1 + n % 2]) == 0);
        f = play(p, 5);
        int big = n % 2;
        assert(f.width == (big ? 1280 : 720) && f.height == (big ? 720 : 576));
        assert(f.matrix == (big ? 709 : 601) && f.aspect_w == 16 && f.aspect_h == 9 && f.damaged == 0);
        /* The whole plane must be readable. */
        unsigned sum = 0;
        for (int i = 0; i < 3; i++)
            for (int y = 0; y < (i ? f.height / 2 : f.height); y++) sum += f.plane[i][y * f.stride[i] + (i ? f.width / 2 : f.width) - 1];
        assert(dope_reason(p) == 0 && dope_fault(p) == 0 && dope_get_memory(p, text, sizeof text) > 0 && !strncmp(text, "v1 reserve=", 11));
        assert(dope_set(p, "memory", text) == 0 && dope_set(p, "memory", "skräp") == -1);
        dope_info info;
        memset(&info, 1, sizeof info);
        dope_get_info(p, &info, 24); /* One that is built against an older, shorter one. */
        assert(info.net_speed > 100000 && info.container[0] == 1);
        memset(&info, 1, sizeof info);
        dope_get_info(p, &info, offsetof(dope_info, depth)); /* One from before the picture's numbers. */
        assert(!strcmp(info.container, "MPEG-TS") && info.reserved == 0 && info.depth == 0x01010101 && info.range == 0x01010101);
        dope_get_info(p, &info, offsetof(dope_info, dolby_vision));
        assert(info.depth == 8 && info.dolby_vision == 0x01010101 && info.atmos == 0x01010101);
        dope_get_info(p, &info, sizeof info);
        assert(info.dolby_vision == 0 && info.atmos == 0);
        assert(info.protection == 0 && info.license == DOPE_LICENSE_NONE && info.license_code == 0 && info.reserved2 == 0 && info.protection_level[0] == 0 && dope_fairplay_link(p, text, sizeof text) == 0);
        assert(is_picture(p, 8, 420, big ? 709 : 601, 709, DOPE_TRANSFER_SDR, DOPE_RANGE_LIMITED));
        dope_get_info(p, &info, sizeof info);
        assert(!strcmp(info.container, "MPEG-TS") && info.video_bitrate > 1000000 && info.video_bitrate < 8000000);
        assert(sum > 0 && state(p).first_frame_ms >= 0 && state(p).shown == 5);
    }

    /* Errors must be seen, without showing the address, and the next channel must work. */
    assert(dope_open(p, argv[3]) == 0);
    for (int n = 0; n < 500 && (dope_error(p, text, sizeof text) == 0 || !strstr(text, "404")); n++) usleep(10000);
    assert(strstr(text, "404") && !strstr(text, "hemlis"));
    assert(dope_error(p, small, sizeof small) > 8 && strlen(small) <= 7);
    unsigned long long event = 0; int gave_up = 0;
    while ((event = dope_event(p, event, text, sizeof text))) { gave_up |= strstr(text, "gives up") != NULL; assert(!strstr(text, "hemlis")); }
    assert(gave_up && dope_reason(p) == DOPE_REASON_MISSING && dope_fault(p) == DOPE_FAULT_STREAM && dope_get_memory(p, text, sizeof text) == 0);
    assert(dope_open(p, "http://hemlis@/") == -1 && dope_error(p, text, sizeof text) > 0 && !strstr(text, "hemlis"));
    assert(dope_open(p, "/finns/inte") == -1 && state(p).open == 0);
    assert(dope_reason(p) == DOPE_REASON_FILE && dope_error(p, text, sizeof text) > 0 && !strstr(text, "finns/inte"));
    assert(dope_open(p, "/tmp") == -1 && dope_reason(p) == DOPE_REASON_FILE && is_picture(p, 0, 0, 0, 0, 0, 0));
    if (geteuid() != 0) assert(dope_open(p, argv[16]) == -1 && dope_reason(p) == DOPE_REASON_FILE); /* May not be read. */
    assert(dope_open(p, "http://hemlis@/") == -1 && dope_reason(p) == DOPE_REASON_OTHER);

    /* A file: pause, seeking and end. */
    assert(dope_open(p, argv[4]) == 0);
    play(p, 3);
    dope_swapped(p); dope_swapped(NULL);
    dope_volume(p, 0.5);
    assert(dope_error(p, text, sizeof text) > 0 && (strstr(text, "ound") || strstr(text, "udio"))); /* plays anyway */
    assert(dope_set(p, "audio-channels", "stereo") == 0);
    dope_pause(p, 1);
    double at = state(p).position;
    usleep(200000);
    dope_info still;
    dope_get_info(p, &still, sizeof still);
    assert(isnan(still.av_sync) && !strcmp(still.container, "Matroska") && still.net_speed == 0);
    assert(state(p).paused && state(p).position == at && dope_next_frame(p, &f, &wait) == 0);
    dope_pause(p, 0);
    assert(state(p).can_seek && state(p).duration > 3.5 && dope_seek(p, 3.0) == 0 && dope_seek(p, 0.0 / 0.0) == -1);
    play(p, 1);
    assert(state(p).position > 2.8 && state(p).position < 3.3);
    for (int n = 0; n < 3000 && !state(p).ended; n++) { dope_next_frame(p, &f, &wait); usleep(wait * 1000); }
    assert(state(p).ended);

    /* Chapters, one picture at a time, still picture, speed and repeat. */
    dope_chapter chapters[3];
    assert(dope_chapters(p, NULL, 0) == 2 && dope_chapters(p, chapters, 3) == 2 && chapters[0].start == 0 && chapters[0].end == 1.5);
    assert(chapters[1].start == 1.5 && fabs(chapters[1].end - 4) < 0.1 && !strcmp(chapters[1].title, "Mitten å"));
    assert(dope_set(p, "text-language", "sv") == 0 && dope_seek(p, 0) == 0);
    play(p, 5);
    assert(dope_seek(p, 1.0) == 0);
    play(p, 1);
    assert(fabs(state(p).position - 1.0) < 0.041 && dope_step(p, 1) == 0 && state(p).paused);
    play(p, 1);
    at = state(p).position;
    assert(dope_step(p, 0) == 0);
    play(p, 1);
    assert(fabs(at - state(p).position - 0.04) < 0.002);
    uint8_t *png = dope_still(p, 0, &size);
    assert(png && size > 1000 && !memcmp(png, "\x89PNG", 4) && png[18] == 1024 / 256 && png[19] == 0 && png[22] == 576 / 256 && png[23] == 576 % 256);
    size_t written;
    uint8_t *with = dope_still(p, 1, &written);
    assert(with && (size != written || memcmp(png, with, size)));
    dope_still_free(png, size);
    dope_still_free(with, written);
    dope_still_free(NULL, 0);
    assert(dope_set(p, "crop", "0,0,360,576") == 0 && dope_set(p, "rotate", "90") == 0);
    png = dope_still(p, 0, &size);
    assert(png && png[18] == 576 / 256 && png[19] == 576 % 256 && png[22] == 2 && png[23] == 0);
    dope_still_free(png, size);
    assert(dope_set(p, "crop", "") == 0 && dope_set(p, "rotate", "") == 0);
    assert(dope_set(p, "text-language", "") == 0);
    assert(dope_seek(p, 0) == 0 && dope_set(p, "speed", "3") == 0);
    dope_pause(p, 0);
    play(p, 1);
    double from_here = state(p).position;
    struct timespec a, b;
    clock_gettime(CLOCK_MONOTONIC, &a);
    play(p, 25);
    clock_gettime(CLOCK_MONOTONIC, &b);
    double took = (b.tv_sec - a.tv_sec) + (b.tv_nsec - a.tv_nsec) / 1e9, speed = (state(p).position - from_here) / took;
    printf("fart %.2f\n", speed);
    assert(speed > 2 && speed < 4);
    assert(dope_repeat(p, 2, 1) == -1 && dope_repeat(p, 3.4, -1) == 0 && dope_seek(p, 3.4) == 0);
    for (int n = 0, back = 0; back < 2; n++) {
        assert(n < 3000);
        double before = state(p).position;
        dope_next_frame(p, &f, &wait);
        back += state(p).position < before - 0.2;
        usleep(wait * 1000);
    }
    assert(dope_repeat(p, -1, -1) == 0 && dope_set(p, "speed", "1") == 0);

    dope_track tracks[4];
    assert(dope_tracks(p, NULL, 0) == 2 && dope_tracks(p, tracks, 4) == 2);
    dope_track sound = tracks[0].kind == DOPE_AUDIO ? tracks[0] : tracks[1], words = tracks[0].kind == DOPE_TEXT ? tracks[0] : tracks[1];
    assert(sound.selected && !strcmp(sound.codec, "MPEG") && !words.selected && !strcmp(words.codec, "SRT") && !strcmp(words.language, "swe"));
    assert(dope_track_atmos(p, sound.id) == 0 && dope_track_atmos(p, -5) == 0 && dope_track_atmos(NULL, 0) == 0);
    assert(dope_set(p, "text-language", "en, sv") == 0 && dope_tracks(p, tracks, 4) == 2 && tracks[0].selected && tracks[1].selected);
    assert(dope_choose(p, DOPE_TEXT, DOPE_OFF) == 0 && dope_tracks(p, tracks, 4) == 2 && !(tracks[0].selected && tracks[1].selected));
    assert(dope_choose(p, DOPE_TEXT, words.id) == 0 && dope_choose(p, DOPE_AUDIO, words.id) == -1 && dope_choose(p, 7, 0) == -1);

    /* Subtitles of your own, from a file and from the network, and two at the same time. */
    int64_t own = dope_add_text(p, argv[8], "swe", "Min egen"), far = dope_add_text(p, argv[9], NULL, NULL);
    assert(own > 0 && far > own && dope_add_text(p, NULL, NULL, NULL) == -1 && dope_add_text(p, "http://hemlis@/", NULL, NULL) == -1);
    assert(dope_choose(p, DOPE_TEXT, own) == 0 && dope_choose(p, DOPE_SECOND_TEXT, own) == -1 && dope_choose(p, DOPE_SECOND_TEXT, far) == 0);
    assert(dope_tracks(p, tracks, 4) == 4 && tracks[2].id == own && tracks[2].selected && !tracks[2].second && !strcmp(tracks[2].name, "Min egen"));
    assert(tracks[3].id == far && !tracks[3].selected && tracks[3].second && dope_choose(p, DOPE_SECOND_TEXT, DOPE_OFF) == 0);
    int64_t gone = dope_add_text(p, "/finns/inte.srt", NULL, NULL);
    assert(gone > far);
    for (int n = 0; dope_tracks(p, NULL, 0) > 4; n++) { assert(n < 1000); usleep(5000); }
    assert(dope_error(p, text, sizeof text) > 0 && strstr(text, "Subtitle") && dope_choose(p, DOPE_TEXT, gone) == -1);
    /* From the same host as the channel the custom headers are sent along. */
    dope_player *other = dope_new("finnsinte");
    assert(dope_add_text(other, argv[8], NULL, NULL) == -1);
    assert(dope_set(other, "header:X-Prov", "ja") == 0 && dope_open(other, argv[10]) == 0);
    play(other, 1);
    assert((own = dope_add_text(other, argv[11], NULL, NULL)) > 0 && dope_choose(other, DOPE_TEXT, own) == 0);
    for (int n = 0; dope_tracks(other, NULL, 0) > 1; n++) { assert(n < 1000); usleep(5000); }
    dope_free(other);

    dope_stop(p);
    assert(dope_tracks(p, tracks, 4) == 0 && dope_choose(p, DOPE_TEXT, DOPE_AUTO) == -1);
    assert(state(p).open == 0 && dope_error(p, text, sizeof text) == 0 && text[0] == 0);

    /* A broadcast that can be seeked in: 60 segments of one second. */
    double from = -1, to = -1;
    assert(dope_get_window(p, &from, &to) == 0 && from == -1);
    assert(dope_open(p, argv[5]) == 0);
    play(p, 5);
    dope_info info;
    dope_get_info(p, &info, sizeof info);
    assert(!strcmp(info.container, "HLS"));
    assert(state(p).can_seek && dope_get_window(p, &from, &to) == 1 && dope_get_window(p, NULL, NULL) == 1);
    assert(to - from > 50 && to - from < 60 && state(p).position >= from && state(p).position <= to + 1);
    dope_stop(p);

    /* PQ is seen in the information, HLG too, and an ordinary picture is zero. */
    for (int n = 0; n < 3; n++) {
        assert(dope_open(p, argv[n < 2 ? 6 + n : 4]) == 0);
        play(p, 1);
        assert(hdr(p) == (n + 1) % 3);
        if (n < 2) assert(is_picture(p, 10, 420, 2020, 2020, n ? DOPE_TRANSFER_HLG : DOPE_TRANSFER_PQ, DOPE_RANGE_LIMITED));
    }
    /* Denser chroma, and the full range. */
    assert(dope_open(p, argv[14]) == 0);
    play(p, 1);
    assert(is_picture(p, 8, 444, 709, 709, DOPE_TRANSFER_SDR, DOPE_RANGE_FULL));
    assert(dope_open(p, argv[15]) == 0);
    play(p, 1);
    assert(is_picture(p, 10, 422, 601, 709, DOPE_TRANSFER_SDR, DOPE_RANGE_LIMITED));
    dope_stop(p);
    assert(is_picture(p, 0, 0, 0, 0, 0, 0));

    /* How close to the limit, and the test of the GPU. What it answers depends on the computer. */
    dope_load load;
    dope_try card;
    memset(&load, 1, sizeof load);
    dope_get_load(p, &load, sizeof load);
    dope_get_try(p, &card, sizeof card);
    assert(load.load == 0 && load.on_card == 0 && load.strain == DOPE_STRAIN_NONE && card.state == DOPE_TRY_NONE);
    assert(dope_try_card(p) == -1 && dope_try_card(NULL) == -1);
    assert(dope_open(p, argv[1]) == 0);
    play(p, 3);
    assert(dope_try_card(p) == -1); /* No GPU decodes MPEG-2 with us. */
    memset(&card, 1, sizeof card);
    dope_get_try(p, &card, 8); /* One that is built against a shorter one. */
    assert(card.state == DOPE_TRY_UNSUPPORTED && card.compared == 0 && card.why[0] == 1);
    /* If the GPU already decodes there is nothing to test, so here the film runs in software. */
    assert(dope_set(p, "hwdec", "no") == 0 && dope_open(p, argv[17]) == 0);
    play(p, 30);
    assert(dope_try_card(p) == 0 && dope_try_card(p) == 0);
    dope_get_try(p, &card, sizeof card);
    assert(card.state == DOPE_TRY_WORKING);
    for (int n = 0; dope_get_try(p, &card, sizeof card), card.state == DOPE_TRY_WORKING; n++) { assert(n < 5000); dope_next_frame(p, &f, &wait); usleep(5000); }
    dope_get_load(p, &load, sizeof load);
    printf("prov: %d, %d bilder, %.2f ms mot %.2f av %.2f, \"%s\", \"%s\", \"%s\"\n", card.state, card.compared, card.card_ms, card.software_ms, card.interval_ms, card.card, card.driver, card.why);
    printf("last: %.3f, %.2f ms av %.2f, %d karnor\n", load.load, load.picture_ms, load.interval_ms, load.cores);
    assert(card.state >= DOPE_TRY_GOOD && card.state <= DOPE_TRY_NO_ANSWER && (card.state == DOPE_TRY_GOOD) == !card.why[0]);
    assert(load.load > 0 && load.picture_ms > 0 && load.interval_ms > 39 && load.interval_ms < 41 && load.cores > 0);
    dope_stop(p);
    assert(dope_set(p, "hwdec", "yes") == 0);
    dope_get_try(p, &card, sizeof card);
    assert(card.state == DOPE_TRY_NONE);
    assert(hdr(p) == 0);

    /* Records from the same connection, and never over a file that exists. */
    assert(dope_set(p, "timeshift", "100") == 0 && dope_open(p, argv[12]) == 0);
    play(p, 3);
    assert(dope_record(p, argv[4]) == -1 && dope_record(p, argv[13]) == 0 && dope_record(p, argv[13]) == -1);
    for (int n = 0; n < 500 && dope_recorded(p) < 300000; n++) { dope_next_frame(p, &f, &wait); usleep(10000); }
    assert(dope_recorded(p) >= 300000 && dope_record(p, NULL) == 0 && dope_recorded(p) == -1);
    dope_recording made;
    for (int n = 0; dope_get_recording(p, &made, sizeof made), made.state < 3; n++) { assert(n < 2000); usleep(5000); } /* The disk can be busy. */
    assert(made.state == 3);
    int told = 0;
    for (event = 0; (event = dope_event(p, event, text, sizeof text));) told |= strstr(text, "the recording") != NULL;
    assert(told && dope_set(p, "timeshift", "") == 0);
    dope_stop(p);

    /* Without a channel, and paused. */
    woken(p);
    assert(dope_open(p, argv[1]) == 0);
    for (int n = 0; n < 5; n++) assert(dope_wait_frame(p, 3000) == 1);
    dope_pause(p, 1);
    woken(p);
    dope_pause(p, 0);
    dope_stop(p);

    /* Closed in the middle of a channel. */
    assert(dope_wait_frame(p, 30) == 0);
    assert(dope_open(p, argv[1]) == 0);
    for (int n = 0; n < 5; n++) assert(dope_wait_frame(p, 3000) == 1);
    assert(state(p).shown == 5);
    dope_free(p);
    dope_free(NULL);
    assert(dope_open(NULL, "x") == -1 && dope_next_frame(NULL, &f, &wait) == 0 && dope_error(NULL, NULL, 0) == 0 && dope_wait_frame(NULL, 5) == 0);
    assert(!dope_gl_new(NULL, NULL, text, sizeof text) && strlen(text) > 0);
    dope_gl_hdr(NULL, 1);
    assert(dope_overlay(NULL, 1, 0, 0, 1, 1, 4, (const uint8_t *)"abcd") == -1);
    dope_gl_free(NULL);
    puts("klart");
    return 0;
}
"##;

fn film(size: &str, format: &str) -> Vec<u8> {
    let picture = format!("testsrc2=s={size}:r=25,setsar=1,setdar=16/9");
    ffmpeg(
        &["-f", "lavfi", "-i", &picture, "-f", "lavfi", "-i", "sine", "-t", "4", "-c:v", "mpeg2video", "-b:v", "4M",
          "-c:a", "mp2", "-f", format],
        &[],
    )
}

#[test]
fn ett_program_i_c() {
    let channels = [film("720x576", "mpegts"), film("1280x720", "mpegts")];
    let sent = channels[0].clone();
    let server = Server::single(move |r, s| match r.path.as_str() {
        "/hemlis/1" => respond(s, "200 OK", "", &channels[0]),
        "/hemlis/5" => {
            let begun = std::time::Instant::now();
            s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n").is_ok()
                && live(s, &channels[0], 0, channels[0].len(), || (begun.elapsed().as_secs_f64() / 12.0).min(1.0)) // Slowly, so that it does not have time to end.
        }
        "/hemlis/2" => respond(s, "200 OK", "", &channels[1]),
        "/hemlis/4" => respond(s, "200 OK", "", format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n{}", "#EXTINF:1,\n1\n".repeat(60)).as_bytes()),
        _ => respond(s, "404 Not Found", "", b""),
    });
    // Another computer must not get our own headers, which can be keys.
    let channel = film("720x576", "mpegts");
    let second = Server::new(move |r, s| match r.path.as_str() {
        "/kanal" => respond(s, "200 OK", "", &channel),
        "/text.srt" => respond(s, "200 OK", "", b"1\n00:00:00,000 --> 00:00:03,000\nHej\n"),
        _ => respond(s, "404 Not Found", "", b""),
    });
    let library = library();
    let source = Temp::with("prov.c", PROGRAM.as_bytes());
    let words = Temp::with("prov.srt", b"1\n00:00:00,000 --> 00:00:03,000\nHej\n");
    // To a file, since in a pipe the length cannot be written at the start afterwards.
    let movie = Temp::new("prov.mkv");
    let chapter = |from, to, name| format!("[CHAPTER]\nTIMEBASE=1/1000\nSTART={from}\nEND={to}\ntitle={name}\n");
    let chapters = format!(";FFMETADATA1\n{}{}", chapter(0, 1500, "Början"), chapter(1500, 4000, "Mitten å"));
    let chapters = Temp::with("kapitel.txt", chapters.as_bytes());
    let add = ["-f", "matroska", "-i", "pipe:0", "-i", &words.0, "-i", &chapters.0, "-map", "0", "-map", "1", "-map_chapters", "2", "-c", "copy", "-metadata:s:s:0", "language=swe",
        "-disposition:s:0", "0", "-y", &movie.0, "-map", "0:v", "-t", "0.1", "-f", "null"];
    ffmpeg(&add, &film("720x576", "matroska"));
    let deep = ["smpte2084", "arib-std-b67"].map(|curve| {
        let args = ["-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=1", "-pix_fmt", "yuv420p10le", "-c:v", "libx265", "-x265-params"];
        let params = format!("log-level=error:pools=2:colorprim=bt2020:transfer={curve}:colormatrix=bt2020nc");
        Temp::with(&format!("{curve}.mkv"), &ffmpeg(&[&args[..], &[&params, "-f", "matroska"]].concat(), &[]))
    });
    let dense = [("yuv444p", "colormatrix=bt709:fullrange=on"), ("yuv422p10le", "bframes=0")].map(|(pixels, params)| {
        let args = ["-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=1", "-pix_fmt", pixels, "-c:v", "libx264", "-x264-params", params, "-f", "matroska"];
        Temp::with(&format!("{pixels}.mkv"), &ffmpeg(&args, &[]))
    });
    let args = ["-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=20", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-f", "mpegts"];
    let long = Temp::with("lang.ts", &ffmpeg(&args, &[]));
    let locked = Temp::with("last.mkv", b"hemligt");
    std::fs::set_permissions(&locked.0, std::os::unix::fs::PermissionsExt::from_mode(0)).unwrap();
    let program = Temp::new("prov-c");
    let include = concat!(env!("CARGO_MANIFEST_DIR"), "/include");
    let built = Command::new("cc")
        .args(["-std=c11", "-D_DEFAULT_SOURCE", "-Wall", "-Wextra", "-Werror", "-I", include, "-o"])
        .args([&program.0, &source.0])
        .arg(&library)
        .arg("-lm")
        .status()
        .unwrap();
    assert!(built.success());
    let recording = Temp::new("inspelning.ts");
    let output = Command::new(&program.0)
        .args([server.url("/hemlis/1"), server.url("/hemlis/2"), server.url("/hemlis/3")])
        .args([&movie.0, &server.url("/hemlis/4"), &deep[0].0, &deep[1].0, &words.0])
        .args([second.url("/text.srt"), second.url("/kanal"), second.url("/borta.srt")])
        .args([&server.url("/hemlis/5"), &recording.0, &dense[0].0, &dense[1].0, &locked.0, &long.0])
        .env("LD_LIBRARY_PATH", library.parent().unwrap())
        .output()
        .unwrap();
    let text = String::from_utf8_lossy(&[output.stdout, output.stderr].concat()).into_owned();
    assert!(output.status.success() && text.contains("klart"), "{text}");
    text.lines().filter(|l| l.starts_with("prov: ") || l.starts_with("last: ")).for_each(|l| println!("{l}"));
    let recorded = recording.read();
    assert!(recorded.len() >= 300_000);
    // The file is remuxed, but every packet is untouched and nothing is missing in between.
    let original = Temp::with("sant.ts", &sent);
    let packets = |path: &str, kind: &str| -> Vec<String> {
        let found = ffprobe(&["-select_streams", kind, "-show_packets", "-show_entries", "packet=data_hash"], path);
        found.iter().filter_map(|p| p.get("data_hash").cloned()).collect()
    };
    for kind in ["v", "a"] {
        let (all, ours) = (packets(&original.0, kind), packets(&recording.0, kind));
        assert!(ours.len() > 5 && all.windows(ours.len()).any(|w| w == ours), "samma innehåll, {kind}: {} av {}", ours.len(), all.len());
    }
    let keyed: Vec<_> = second.requests().iter().map(|r| (r.path.clone(), r.head.contains("X-Prov: ja"))).collect();
    assert_eq!(keyed, [("/text.srt", false), ("/kanal", true), ("/borta.srt", true)].map(|(p, k)| (p.to_owned(), k)));
    assert_eq!((server.most_open(), server.refused()), (1, 0), "aldrig två förbindelser");
}
