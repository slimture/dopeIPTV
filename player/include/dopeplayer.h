/* dopeplayer: a player to build into other programs.
 *
 * All functions may be called from any thread, except dope_free, which must be the last call.
 * Texts are UTF-8. Addresses often contain passwords and are never shown in the errors that
 * come from here.
 *
 * C programs on Linux that use https should ignore SIGPIPE. Python already does. On iOS and
 * tvOS the app must start its own AVAudioSession, and pause when it is interrupted. On Android
 * dope_set_tls is required for https. See also docs/plattformar.md.
 *
 * This is how it is used:
 *     dope_player *p = dope_new(NULL);
 *     dope_open(p, "http://...");
 *     over and over, after wait ms:
 *         if (dope_next_frame(p, &frame, &wait) == 1) draw frame;
 *     dope_free(p);
 *
 * The address can be a file, http://, https://, rtsp://, rtsps://, rtmp://, rtmps://, srt://,
 * udp://@group:port or rtp://@group:port (MPEG-TS). A group can be limited to one
 * sender: udp://sender@group:port. With a proxy, udp, rtp and srt are refused.
 */
#ifndef DOPEPLAYER_H
#define DOPEPLAYER_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Increases when something here changes so that old programs stop working. */
#define DOPE_API 1

typedef struct dope_player dope_player;

/* A picture in three planes: luma, blue and red. The colors have half the
 * size in both directions. The pointers are valid until the next dope_next_frame,
 * dope_wait_frame, dope_open, dope_stop or dope_free. */
typedef struct dope_frame {
    const uint8_t *plane[3];
    int32_t stride[3];
    int32_t width, height;
    /* The shape of the picture on the screen, for example 16 and 9. */
    int32_t aspect_w, aspect_h;
    /* 601 or 709: how the colors are converted to RGB. */
    int32_t matrix;
    /* 1 if something in the picture was lost on the way. */
    int32_t damaged;
} dope_frame;

typedef struct dope_state {
    /* Seconds. Below zero when not known. */
    double position, duration;
    int32_t open, paused, can_seek, ended;
    /* From opening to the first picture, in ms. Below zero until it has been shown. */
    int32_t first_frame_ms;
    /* shown were released in time. dropped were never seen: too late, or replaced by the next
     * one before dope_gl_draw or dope_metal_draw had time to draw them. */
    uint64_t shown, dropped, damaged, stalls, reconnects;
} dope_state;

/* What is playing. Zero is unknown, and the size can change in the middle of a live stream. */
typedef struct dope_media {
    int32_t has_video, has_audio; /* has_video is 1 also for video that cannot be decoded */
    int32_t waiting; /* standing still because data is missing */
    int32_t failed;  /* has given up: dope_error says why */
    int32_t width, height;
    int32_t aspect_w, aspect_h;
    int32_t rate_num, rate_den; /* pictures per second */
    int32_t interlaced;
    int32_t channels, sample_rate;
    int32_t hdr; /* 0 normal picture, 1 PQ (HDR10), 2 HLG */
    double buffered; /* seconds that are read but not played */
    char video_codec[20];
} dope_media;

/* Measurements of what is playing right now. Can grow at the end, so always give the size. */
typedef struct dope_info {
    /* How many seconds after its audio the latest picture was shown. Below zero is
     * before. "audio-delay" is not included. NAN when not known: when paused, without
     * audio or without video. */
    double av_sync;
    int64_t video_bitrate; /* bits per second, measured over about 4 s. 0 is unknown */
    int64_t net_speed;     /* bytes per second from the network, measured over 2 s. 0 for files */
    /* "MPEG-TS", "Matroska", "MP4", "HLS", "DASH", "RTSP" and others. Empty is unknown. */
    char container[20];
    int32_t reserved;
    /* The latest picture, as it arrived. Zero is unknown, and everything is zero before the first.
     * If the stream says nothing about its colors, this is what the player assumes and shows. */
    int32_t depth;      /* bits per sample: 8, 10 or 12 */
    int32_t sampling;   /* chroma sampling: 420, 422, 444, or 400 for black and white */
    int32_t matrix;     /* 601, 709, 2020, or DOPE_MATRIX_RGB and DOPE_MATRIX_DOLBY */
    int32_t primaries;  /* 709, 2020 or DOPE_PRIMARIES_P3. 601 counts as 709 */
    int32_t transfer;   /* a DOPE_TRANSFER */
    int32_t range;      /* DOPE_RANGE_LIMITED (16 to 235) or DOPE_RANGE_FULL (0 to 255) */
    int32_t dolby_vision; /* the profile when the latest picture has Dolby Vision: 5, 7 or 8. Otherwise 0 */
    int32_t atmos;      /* 1 when the audio being played has Atmos. The channels are played, and the
                         * objects only when the audio is sent untouched to an amplifier ("passthrough") */
    /* How the stream is encrypted: DOPE_SYSTEM bits, since the same stream may open with several.
     * 0 is not encrypted or unknown. Stays after an error, so that the program can write its own
     * text about which protection it was. What can be opened with keys (ClearKey) is opened here,
     * and on Android Widevine through the system, see dope_protected_window. */
    int32_t protection;
    int32_t license;      /* how getting a key from the license server went: a DOPE_LICENSE */
    int32_t license_code; /* the HTTP code when license is DOPE_LICENSE_REFUSED, otherwise 0 */
    int32_t reserved2;
    /* The Widevine level of the device, when it is used: "L1" (protected all the way to the screen)
     * or "L3" (software). The system chooses, and the service often gives only low resolution to
     * L3. Otherwise empty. */
    char protection_level[8];
} dope_info;

#define DOPE_SYSTEM_CLEARKEY 1
#define DOPE_SYSTEM_WIDEVINE 2
#define DOPE_SYSTEM_PLAYREADY 4
#define DOPE_SYSTEM_FAIRPLAY 8
#define DOPE_SYSTEM_UNKNOWN 16
#define DOPE_SYSTEM_COMMON 32     /* encrypted, and only the names of the keys are known */

#define DOPE_LICENSE_NONE 0       /* none has been needed, or there is none to ask */
#define DOPE_LICENSE_GRANTED 1
#define DOPE_LICENSE_UNREADABLE 2 /* the license line in "clearkey" or "widevine" asks for something that is not supported */
#define DOPE_LICENSE_REFUSED 3    /* the server refused */
#define DOPE_LICENSE_SILENT 4     /* the server could not be reached. dope_reason is then the network's reason */
#define DOPE_LICENSE_WRONG 5      /* the response was not a license */
#define DOPE_LICENSE_MISSING 6    /* the response lacked the key */
#define DOPE_LICENSE_UNSUPPORTED 7 /* the device has no usable Widevine */
#define DOPE_LICENSE_FORBIDDEN 8  /* there is one to ask, but "license" does not allow it */

#define DOPE_MATRIX_RGB 1
#define DOPE_MATRIX_DOLBY 2 /* Dolby Vision profile 5. The other profiles have the picture in 2020 */
#define DOPE_PRIMARIES_P3 3
#define DOPE_TRANSFER_SDR 1
#define DOPE_TRANSFER_PQ 2  /* HDR10 */
#define DOPE_TRANSFER_HLG 3
#define DOPE_RANGE_LIMITED 1
#define DOPE_RANGE_FULL 2

int32_t dope_api(void);

/* device is the name of an audio device, or NULL for the default. The name is
 * what dope_outputs gives as id: a name in ALSA, an id in Windows, a UID on
 * macOS. On Android a number from AudioDeviceInfo. */
dope_player *dope_new(const char *device);
/* Returns when the connection is closed. NULL is fine. */
void dope_free(dope_player *player);

/* Applies from the next dope_open. Names: "user-agent", "max-bitrate" in bits per
 * second, or "header:Name" for a header of your own. An empty value removes it.
 * "max-height": the greatest height of the picture in HLS and DASH, for example 720. If all are
 * higher, the lightest is taken. If the playlist gives no height it is read from the stream.
 * Applies together with "max-bitrate".
 * "reconnect": "no" reports the first error directly, with dope_error, instead of the
 * player reconnecting by itself. What has already arrived is played to the end. "yes" is the default.
 * A login in the address (http://name:password@host/...) and the headers Authorization and
 * Cookie are sent only to that host, never on to another.
 * "message-language": "sv" gives dope_error, dope_event and all other errors in Swedish, and "en" is
 * the default. Applies immediately, and to the whole program: all players and also the functions
 * without one. dope_reason and dope_fault are the same in both, so compare those and not the text.
 * "proxy": http://name:password@host:port, which everything on the network then goes through.
 * If it does not answer that is an error, never a way around it. "tls-ca-file": a file
 * of issuers to trust instead of the system's. "tls-verify": "no" accepts
 * all certificates, "yes" is the default.
 * "clearkey": keys the user has been given for an encrypted channel or film,
 * as "kid:key" in hex digits, several separated by commas, or as JSON. The same
 * as "license_key" in KODIPROP. It can also be a license server that gives the keys, in
 * the W3C format for ClearKey: just the address, Kodi's "address|headers|body|response" or Kodi's
 * "drm" and "drm_legacy" for org.w3.clearkey. The headers are sent only to that address. Without
 * anything here, the server that the stream itself names is asked, if it names one. They apply until
 * they are replaced or cleared, and never appear in error messages. dope_get_info tells how it went.
 * "widevine": the license server for what is encrypted with Widevine, as "address|headers" or Kodi's
 * "drm" and "drm_legacy" for com.widevine.alpha. The headers are sent only to that address. Empty
 * is the server that the stream itself names, without headers. Used only on Android, where the system
 * has the keys: see dope_protected_window. Can be set everywhere. Applies from the next dope_open.
 * "header:Name" only reaches a license server that is the stream's own (same protocol, host and port),
 * so what another one needs has to be on the line in "clearkey" or "widevine". User-Agent reaches all.
 * "license": who may be asked for keys. "stream" is the default: the server in "clearkey"
 * or "widevine", and otherwise the one the stream itself names. "given" is only the given one, never
 * one that the stream names. "no" is none at all. Keys written in "clearkey" always work. A
 * KODIPROP line in the stream's own playlist is never read. The request goes through "proxy" like
 * everything else. Applies to playback, recording, "timeshift", audio from an address of its own,
 * dope_look and dope_picture. If there is a server that may not be asked, license in dope_get_info is
 * DOPE_LICENSE_FORBIDDEN. Keys for HLS with AES-128 belong to the stream and are fetched anyway.
 * "timeshift": how many MB of a live stream to save, so that it can be paused for
 * long and seeked in: see dope_get_window. 0 is off, and the default. 8 Mbit/s is 60 MB
 * a minute. At most 8192 in memory, which is where it is saved by default. It is the same single
 * connection, also for HLS and DASH, which otherwise only have the window in their playlist.
 * "timeshift-folder": an existing folder to save in instead of in memory. Set it
 * before "timeshift", which may then be larger. The files disappear when the channel is closed,
 * also if the program crashes. If writing fails less is saved, and
 * dope_event says so. Empty is memory.
 * "timeshift-minutes": at most this many minutes, from 1. Empty is no limit.
 * "audio-address": the audio for the picture, from an address of its own and with the same times, as
 * yt-dlp gives. It gets its own connection. "audio-header:Name" is a header that is sent
 * only there, including User-Agent. "header:Name" then applies only to the video. If the audio breaks
 * the video goes on, and dope_event says so. The video decides how long it is. Not saved
 * with "timeshift". Applies only to the next dope_open or dope_record_open.
 * "memory": what dope_get_memory gave the last time the same channel was played. Applies only to
 * the next dope_open.
 * "start": the next dope_open starts this many seconds into the film, instead of opening
 * and then seeking. The first picture is the one shown at that time. Empty or 0 is from the beginning.
 * If seeking is not possible, or it is a live stream, it starts as usual. Applies only to the next one.
 * "follow-schemes": the protocols that may be followed when the response is only a playlist that points
 * onward (M3U, PLS, ASX), separated by commas. Empty is "http,https". The player also knows
 * rtsp, rtsps, rtmp, rtmps, srt, udp and rtp. If the address is refused, dope_reason gives
 * DOPE_REASON_DENIED. The address given to dope_open is always allowed. Applies from the next one.
 * "rtsp-transport": "tcp" is on the same connection, "udp" is beside it. "auto" or
 * empty is TCP, and UDP when the server cannot do that. Encrypted and through a proxy only TCP works.
 * "relay": "yes" when the address is a server in your own app, which itself fetches from
 * the service. It may then be silent for a minute before the player reconnects, because it is
 * the service behind it that is silent. "no" is the default. Applies from the next dope_open.
 * "relay-reason": a DOPE_REASON when the service behind such a server has disconnected, and 0
 * when it is back. dope_reason, dope_error and dope_fault then say so. Applies
 * immediately, and is forgotten at the next dope_open.
 * "max-behind": at most this many seconds behind the broadcast, from 0 to 30, and
 * empty is 30. The player stays as close as the channel tolerates. It slowly moves further
 * behind when the picture has stopped, or almost, and closer again when it has been
 * calm for long. "memory" carries it to the next time. Applies immediately.
 * Applies immediately, and to all channels: "audio-language" and "text-language",
 * in the order the languages are wanted, for example "swe,eng". Without text-language
 * only subtitles marked as forced are shown. "text-forced": "yes" selects only
 * such subtitles by itself, also with text-language: a whole track with the mark, otherwise the
 * pictures in PGS and VobSub that have it. A track from dope_choose is shown in full. DVB and
 * teletext have no such mark. "no" is the default. "deinterlace": "auto"
 * turns interlaced video into twice as many whole frames, and is the default ("yes"
 * is the same thing). "always" does it also when the stream says that the picture is already
 * progressive, for broadcasters that say it wrong. "no" is off.
 * "hwdec": "auto" decodes on the GPU when possible, "yes" also when the driver
 * computes on the CPU, and "no" is the default. Applies from the next channel.
 * "direct" is like "auto", but dope_gl_draw draws the picture directly from the memory of the GPU
 * when OpenGL can. Otherwise it goes through the computer's memory as with "auto".
 * Software always takes over when the GPU cannot handle something, and dope_event says
 * which way it became and why.
 * "video-memory": how many MB the pictures in the software decoder may take, from 64 to
 * 65536. Empty is 3072, and 768 on iOS, tvOS and Android. 4K fits in both, and 8K in the first. If
 * it gets tight, fewer pictures are decoded at the same time. If the picture still does not fit,
 * dope_error says so, with DOPE_REASON_FORMAT, and the audio goes on. Applies from the next channel.
 * The audio, changed while it plays: "audio-output" is an id from
 * dope_outputs, and empty is the system's choice. If the output disappears the default one
 * plays meanwhile, and dope_error says so. "audio-channels": "auto" gives as
 * many channels as the output has, "stereo" mixes down and "surround" sends 5.1
 * or 7.1 even if the output claims to have two. "loudness": "yes" makes channels equally
 * loud using what the broadcaster says about its audio, "no" is the default.
 * "audio-compression": the broadcaster's evening out of loud and quiet, "yes" or
 * "no". Empty is the default: on in Dolby, and in AAC when loudness is on.
 * "passthrough": audio sent untouched to an amplifier over HDMI or S/PDIF,
 * separated by commas: "ac3", "eac3", "dts" (only the core), "dts-hd" and "truehd". Empty is
 * the default. If it does not work the audio is decoded instead, without interruption, and dope_event
 * says which it became and why. Volume zero mutes, but otherwise the amplifier controls
 * how loud it is. At a speed other than 1 it is decoded meanwhile. Available on Linux, and untested on Windows.
 * "speed": the speed, from 0.25 to 4, with the same pitch. "audio-delay" and
 * "text-delay": this many seconds later than in the file, below zero is earlier. The audio
 * can be moved 10 s and the text 60 s. The numbers are written with a decimal point.
 * What the listener does with the audio, immediately and without clicks, only in this player:
 * "equalizer": ten numbers in decibels separated by commas, from -12 to 12, for 31, 62, 125,
 * 250, 500, 1000, 2000, 4000, 8000 and 16000 Hz. Empty is off. "night-mode": "yes"
 * lowers what is loud, so that it is possible to listen quietly. "replaygain": "track"
 * makes songs equally loud using what the files say, "album" whole albums, and "no" is
 * the default. None of it affects audio that is sent untouched to an amplifier.
 * "video": "no" plays only the audio, from the next dope_open and dope_next. The video is never
 * decoded, and is not fetched when it is separate (HLS, DASH and RTSP). Then only the
 * audio in the wanted language is available. "yes" is the default.
 * The look of the subtitles, immediately: "text-size" from 0.25 to 4 times the normal
 * size. "text-position" from 0 (top) to 100 (bottom), for what does not
 * already have a place of its own. "text-color" and "text-background" as #RRGGBB, or
 * #AARRGGBB where AA is how much it covers, for text without colors of its own. Pictures, as
 * in DVD and DVB, can only be moved.
 * How dope_gl_draw, dope_metal_draw and dope_still show the picture, from the next time it is drawn:
 * "brightness", "contrast", "saturation" and "gamma" from -100 to 100, where 0
 * changes nothing. "aspect": the shape of the picture as "16:9" or a number, "stretch"
 * fills the window. "zoom": a number from 0.1 to 10, or "fill" so that no
 * black is visible. "crop": "left,top,width,height" in the picture's own pixels.
 * "rotate": "90", "180" or "270" clockwise, in addition to what the file itself says.
 * "display-rate": the refresh rate of the screen in Hz, from 10 to 1000. The pictures are then placed
 * by the screen's refreshes, if the program calls dope_swapped. Empty or 0 is off, the default.
 * "display-adapt": "yes" lets the speed change by up to 0.2 %, with the same pitch, so that for
 * example 23.976 fits exactly evenly into 24 Hz. "no" is the default. Applies immediately.
 * "visualizer": draws the music in dope_gl_draw and dope_metal_draw when there is no picture: "bars",
 * "freqs" (the same as a curve), "wave" (the sound wave), "spectrum" (tones over time) or
 * "scope" (left against right). dope_wait_frame then gives 1 about 30 times a second. "no"
 * is the default. "visualizer-color": the color, as #RRGGBB. Applies immediately.
 * "sharpen": sharpness from 0 (off, the default) to 3, where 1 is moderate. Not in
 * dope_still. "tone-mapping": how HDR is compressed on a normal screen: "auto" (the
 * default, currently the same as "bt.2390"), "bt.2390", "clip", "mobius", "reinhard" or
 * "hable". "target-peak": how bright the white of the screen is, from 50 to 2000 cd/m². "auto" is
 * 203. These two do nothing with a normal picture, or after dope_gl_hdr. With dope_metal_hdr and
 * dope_show_hdr they apply when the screen does not show HDR.
 * An empty value is the default. dope_still does not follow zoom and stretch.
 * 0 if it worked, otherwise -1. */
int32_t dope_set(dope_player *player, const char *name, const char *value);

/* An audio output on the computer. */
typedef struct dope_output {
    int32_t channels; /* zero is unknown */
    int32_t is_default;
    char id[256];
    char name[128];
} dope_output;
/* Writes at most count outputs and returns how many there are. Can take up to one
 * second if the system's audio server does not answer. Needs no player. On iOS, tvOS
 * and Android the system chooses, and then there is only one. */
int32_t dope_outputs(dope_output *outputs, int32_t count);

/* Lets the program handle the encryption for https itself. Required on Android, where
 * it can only be reached from Java: there each session corresponds to an SSLEngine.
 * The library handles the network, the time limits and the interruptions.
 *
 * wrap encrypts data (which may be NULL when size is 0) and unwrap decrypts.
 * Both write to out, which holds at least 64 kB, and say how much they took and
 * wrote. unwrap takes one record at a time and must not keep anything decrypted. The answer is
 * what the session needs next. wrap without data is called first,
 * and for as long as the answer is DOPE_TLS_WRITE. DOPE_TLS_READ without anything taken
 * means that more must come from the server. DOPE_TLS_READY: the connection is
 * ready and the certificate approved. After an error, error is called and then close. */
#define DOPE_TLS_READY 0
#define DOPE_TLS_READ 1
#define DOPE_TLS_WRITE 2
#define DOPE_TLS_CLOSED 3
#define DOPE_TLS_FAILED -1
typedef int32_t (*dope_tls_step)(void *session, const uint8_t *data, size_t size, size_t *taken,
                                 uint8_t *out, size_t room, size_t *made);
typedef struct dope_tls {
    void *user;
    /* A new session to host, or NULL. verify is 0 after "tls-verify" "no",
     * and ca_file is from "tls-ca-file", or NULL for the system's issuers.
     * If verify is 1, both issuer and name (or IP address) must be checked. */
    void *(*open)(void *user, const char *host, int32_t verify, const char *ca_file);
    dope_tls_step wrap, unwrap;
    /* Why it failed. Writes like dope_error. */
    size_t (*error)(void *session, char *text, size_t size);
    void (*close)(void *session);
} dope_tls;
/* Applies from the next dope_open. Copied, but user must remain until
 * dope_free. The calls come from the library's threads, for one session at a time from
 * one thread. NULL gives the system's encryption again. 0 if it worked, otherwise -1. */
int32_t dope_set_tls(dope_player *player, const dope_tls *tls);

/* A folder with your own fonts for the subtitles (ttf, otf, ttc), used before
 * the system's. Applies to the whole program, from the next dope_gl_new. NULL removes it.
 * 0 if there is any font there, otherwise -1. */
int32_t dope_font_folder(const char *folder);

/* A file or address. Changes channel if something is already playing: the old
 * connection is always closed first. 0 if it worked, otherwise -1. Errors that come
 * later appear in dope_error. */
int32_t dope_open(dope_player *player, const char *address);
void dope_stop(dope_player *player);

void dope_pause(dope_player *player, int32_t paused);
/* 0 if it worked, otherwise -1. */
int32_t dope_seek(dope_player *player, double seconds);
/* Pauses and shows the next picture, or the previous one when forward is 0. The previous one
 * requires that seeking is possible. The picture arrives like others, through dope_next_frame
 * or dope_wait_frame. 0 if it worked, otherwise -1. */
int32_t dope_step(dope_player *player, int32_t forward);
/* Plays over and over between two times, in seconds. If to is below zero the end
 * applies, and if from is below zero it stops repeating. Does not jump to from immediately. Applies
 * until the next dope_open. 0 if it worked, otherwise -1. */
int32_t dope_repeat(dope_player *player, double from, double to);

/* A chapter, in seconds. end is below zero when not known. */
typedef struct dope_chapter {
    double start, end;
    char title[240];
} dope_chapter;
/* Writes at most count chapters, in order, and returns how many there are. */
int32_t dope_chapters(dope_player *player, dope_chapter *chapters, int32_t count);

/* The picture being shown, as a PNG in memory in the right shape and rotation, with
 * subtitles if text is 1. NULL if there is none. Takes a while, so preferably do it
 * in a thread of its own. Returned with dope_still_free. */
uint8_t *dope_still(dope_player *player, int32_t text, size_t *size);
/* NULL is fine. size is the one from dope_still. */
void dope_still_free(uint8_t *png, size_t size);

/* From and to which time a live stream can be seeked, in the same seconds as
 * position. The window moves all the time. 1 if there is one, otherwise 0. */
int32_t dope_get_window(dope_player *player, double *from, double *to);
/* The earliest and latest time that is already fetched, so that it can be shown
 * without the network: everything saved with "timeshift", otherwise what the player has
 * ahead. 1 if there is anything, otherwise 0. */
int32_t dope_get_buffer(dope_player *player, double *from, double *to);

/* Records what is playing to a new file, without transcoding and from the same connection.
 * If the name ends in .mp4 or .mkv it becomes one of those, and otherwise MPEG-TS. All audio and
 * subtitles that fit in the format are included: MP4 takes no subtitles. Starts at
 * the first key frame after what is shown, and continues during a pause. With "timeshift"
 * on it starts just before what is shown instead (but only once the stream has got going), and reads
 * from memory on its own: a pause, however long, and seeking are not noticeable in the file. A file
 * that has something in it is never overwritten. NULL stops, and returns when the file is finished or
 * after one second: if the disk is very busy it takes longer, and state becomes 3 when everything is
 * safely on it. dope_open, dope_stop and dope_free also stop it, but in a film it is
 * finished when the film has been read. When a recording is finished, and how it went, is also in
 * dope_event as long as something is open. One at a time. 0 if it worked, otherwise -1: see
 * dope_record_error. */
int32_t dope_record(dope_player *player, const char *path);
/* Like dope_record, but from a time back, in the same seconds as dope_get_window. Starts
 * up to about three seconds before from. Requires "timeshift" and MPEG-TS, otherwise it starts
 * like dope_record. What is no longer in memory is not included. */
int32_t dope_record_from(dope_player *player, const char *path, double from);
/* Records or downloads address with a connection of its own and the same
 * settings from dope_set, without anything having to be playing. A file on disk also
 * works: that is how a finished recording in TS becomes MP4 or MKV. If the account only allows one
 * connection, nothing else may be played from it at the same time. dope_open and dope_stop
 * do not touch it. If the connection breaks it tries again until dope_record with NULL. */
int32_t dope_record_open(dope_player *player, const char *address, const char *path);

/* Recording, conversion and extraction that can also go to the program instead of
 * to a file, and come from it. How it should turn out is chosen beforehand with dope_set:
 *
 *   "record-format"         "ts", "mp4", "mkv", "hls", "wav" or "vtt". Empty: the name of the
 *                           file decides (.m3u8 is HLS), and to write it becomes TS
 *   "record-audio"          "copy" touches nothing (default), "fit" converts what does not fit in
 *                           the format to AAC in stereo (default in HLS), "aac" converts everything
 *                           that is not already AAC in mono or stereo, "ac3" everything that is not
 *                           already AC-3, and "eac3" everything that is not AC-3 or E-AC-3. Those two
 *                           become 5.1 when the audio has more than two channels, otherwise stereo
 *   "record-audio-track"    only these audio tracks, as "2" or "0,2": the number is audio_number in
 *                           dope_look, counted from 0 among all audio, also the silent ones. Empty is
 *                           all. Takes precedence over the languages. If the audio tracks are separate
 *                           in HLS or DASH, only the first of them is fetched. A number that does not
 *                           exist is reported when it is finished
 *   "record-audio-bitrate"  in bits per second for audio that is converted, 32000 to 1024000. Otherwise
 *                           192000, and in 5.1 448000 in AC-3 and 384000 in E-AC-3. AC-3 takes the
 *                           nearest that exists, at most 640000, and AAC at most 512000
 *   "record-segment"        the length of the segments in HLS, in seconds, otherwise 6. They start at
 *                           a key frame if possible, and can therefore become longer
 *   "record-segment-most"   no segment in HLS becomes longer than this, not even the first, 0.5 to
 *                           60 seconds. A segment is then cut between the key frames when
 *                           needed, and can only be played after the one before it.
 *                           EXT-X-TARGETDURATION becomes the number, rounded. If it is a little longer
 *                           than "record-segment" a key frame comes first more often. The last segment
 *                           can include another tenth of a second of the audio. 0 (default) is as above
 *   "record-window"         this many segments remain in the playlist in a live stream, at least 3.
 *                           Older files are removed. 0 (default) is as for a film: everything remains
 *   "record-text"           which subtitle goes to "vtt", counted from 0
 *
 * The video can be converted to H.264, in 8 bits, progressive frames and normal colors (SDR):
 *
 *   "record-video"          "copy" touches nothing (default), "h264" always converts, "fit" converts
 *                           what does not fit in the format or is not ordinary H.264, and what
 *                           is larger or has a higher rate than below. Empty is "fit" if any of
 *                           height, rate and burn-text is chosen, otherwise "copy"
 *   "record-video-bitrate"  bits per second on average, from 100000. Empty: by size and
 *                           frame rate, 6 Mbit/s in 1080p25 and 8.5 in 1080p50. At most a
 *                           quarter more
 *   "record-video-height"   at most this high, from 64 to 2304, and as wide as fits in 16:9.
 *                           Never becomes larger than it is
 *   "record-video-rate"     at most this many pictures per second. If there are more, every other one
 *                           is removed, or more, so 50 becomes 25 when it says 30
 *   "record-video-threads"  the decoder and the encoder get this many threads each, 1 to 64. Empty:
 *                           three quarters of the computer's, at most 8. They yield to everything
 *                           else the program does (not on Windows)
 *   "record-video-hwdec"    "auto" decodes the film on the GPU when possible, "yes" also when
 *                           the driver computes on the CPU, "no" is the default. Only
 *                           the decoding: the video is always encoded in software. Software takes
 *                           over when the GPU cannot handle something, and dope_event says which it
 *                           became. Not affected by "hwdec"
 *   "record-burn-text"      the subtitle to show in the picture, counted from 0 among all
 *                           DOPE_TEXT from dope_look, also those that are pictures (DVB, PGS, VobSub).
 *                           It is then not in the file separately
 *   "record-live"           "yes" prefers skipping pictures to falling behind, and has the shortest
 *                           delay. "no" takes the time it takes. Empty: "yes" for a live stream
 *                           from the network and for what is playing, otherwise "no"
 *
 * dope_event says what the video becomes, and when pictures are skipped because the computer cannot
 * keep up. dropped in dope_get_recording counts them.
 *
 * They also apply to dope_record, dope_record_from and dope_record_open.
 *
 * HLS becomes several files next to path: playlists, segments in fMP4 and subtitles in WebVTT. WAV is
 * one audio track in 16 kHz mono with 16 bits. VTT is a subtitle that is text, not pictures. */

/* Receives what is finished, in order and from the library's own thread. name is NULL when
 * it is a single stream (TS, fragmented MP4, MKV, WAV, VTT). In HLS it is the name of the file, with
 * the whole content at once: the same name again replaces it, and data NULL means that the file should
 * be removed. "master.m3u8" is the main playlist, and comes when it is possible to start playing. data
 * is only valid during the call. Return 0, or something else to stop. If it takes time, a source of
 * your own has to wait, but what is playing never waits: then a part is missing. */
typedef int32_t (*dope_write)(void *user, const char *name, const uint8_t *data, size_t size);
/* Puts at most size bytes of a stream in data, and returns how many. May wait. 0 is the end
 * and below zero an error. Called from a thread of its own, one call at a time. */
typedef int64_t (*dope_read)(void *user, uint8_t *data, size_t size);

/* Fill with zeros first. Can grow at the end. */
typedef struct dope_job {
    /* Files or addresses that are read one after the other, into a single film with
     * times that continue. With count 0 and without read, what is playing is taken. */
    const char *const *addresses;
    int32_t count;
    double start;       /* starts this many seconds into the first one, at the key frame before.
                         * For what is playing: from a time as in dope_record_from */
    dope_read read;     /* or read from the program */
    const char *path;   /* a new file */
    dope_write write;   /* or hand over to the program: one of them */
    void *user;         /* for read and write */
} dope_job;
/* Like dope_record_open, and stops with dope_record NULL. size is sizeof(dope_job). Everything
 * is copied except user. read and write must not call anything here with the same player, and can
 * be called until dope_get_recording gives state 3 or 4. dope_free waits for them to return,
 * so read must give something or 0 when the program wants to stop. */
int32_t dope_record_job(dope_player *player, const dope_job *job, size_t size);

/* What a file or stream contains. */
typedef struct dope_contents {
    double seconds;     /* 0 when the length is not known, as in a live stream */
    int32_t count;      /* how many tracks there are, even if not all of them fit */
    int32_t reserved;
    char container[20]; /* as in dope_info */
    char error[236];    /* why it failed, without address */
    int32_t reason;     /* a DOPE_REASON when it failed, otherwise 0 */
    int32_t reserved2;
} dope_contents;
typedef struct dope_content {
    int32_t kind;       /* 0 video, otherwise DOPE_AUDIO or DOPE_TEXT */
    int32_t is_default, forced, hearing_impaired, described;
    int32_t width, height, aspect_w, aspect_h;
    int32_t turn;       /* how many degrees clockwise the picture should be rotated */
    int32_t hdr;        /* 0 no, 1 PQ, 2 HLG */
    int32_t sample_rate, channels;
    int32_t text_number; /* for "record-text", or -1 when it is not text */
    double rate;        /* pictures per second */
    char codec[20];     /* as in dope_track and dope_media */
    char format[40];    /* as in CODECS in HLS, for example "avc1.64001f", or empty */
    char language[20];
    char name[128];
    int32_t layer;      /* 1 or 2 when codec is "MPEG", 3 when it is "MP3", otherwise 0: not known or something else */
    int32_t audio_number; /* for "record-audio-track", or -1 when it is not audio */
    int32_t atmos;      /* 1 when the audio has Atmos */
    int32_t reserved;
} dope_content;
/* Checks what address contains, without playing and without disturbing what is playing:
 * only the settings from dope_set are used. Reads the beginning, and the end of a file in TS. Gives
 * at most count tracks. size is sizeof(dope_contents) and each is sizeof(dope_content). Waits
 * for the network, so do it in a thread of its own. 0 if it worked, otherwise -1. Zero is unknown. */
int32_t dope_look(dope_player *player, const char *address, dope_contents *contents, size_t size,
                  dope_content *tracks, size_t each, int32_t count);
/* The picture this many seconds into address, as a PNG that is at most width pixels wide (0: as it
 * is). It is made in the same shape and colors as dope_still, and returned with
 * dope_still_free. In a live stream it is the first one that arrives. Waits, like dope_look. */
uint8_t *dope_picture(dope_player *player, const char *address, double seconds, int32_t width, size_t *size);

/* How many bytes have been written, or -1 when nothing is being recorded. */
int64_t dope_recorded(dope_player *player);

/* How the recording is going, or how the latest one went. Can grow at the end. */
typedef struct dope_recording {
    /* 0 none, 1 waiting for the connection or a key frame, 2 recording, 3 finished,
     * 4 ended because of an error. What was written remains and is playable. If an MP4
     * or MKV ends at least two seconds before what the file itself says, that is also an error, with
     * DOPE_REASON_CUT. An MKV without length and a fragmented MP4 do not always say, and TS never. */
    int32_t state;
    int32_t omitted;    /* tracks that cannot be saved, the names are in dope_record_error */
    double seconds;     /* the length of the recording */
    int64_t bytes;
    int64_t reconnects; /* times the connection broke and a new one was opened */
    int64_t joined;     /* times the timeline was joined: something was missing or jumped */
    int64_t skipped;    /* pictures that are not included, because they were based on something missing */
    int64_t dropped;    /* packets that are not included, because the disk could not keep up */
    double started;     /* how many seconds into the source it really starts: at a
                         * key frame. Below 0 when it cannot be known, as in a live stream */
    int64_t missing;    /* segments in an HLS film that were not on the server and were skipped */
    int32_t reason;     /* a DOPE_REASON for what dope_record_error says, otherwise 0 */
    int32_t reserved;
} dope_recording;
/* size is sizeof(dope_recording). */
void dope_get_recording(dope_player *player, dope_recording *recording, size_t size);
/* Why the recording failed, why it is waiting right now, or what is not included even though
 * it worked. Never any address. Like dope_error, and the reason is in dope_recording. */
size_t dope_record_error(dope_player *player, char *text, size_t size);

/* What the song is called, as the file or radio station says it, from the moment it is heard.
 * name is "title", "artist", "album", "album-artist", "composer", "genre", "date",
 * "track" (as "3/12"), "disc", "comment", "lyrics" or "station". "cover" gives
 * the type of the cover, as "image/jpeg". Writes like dope_error, and is empty when
 * not known. Cheap to ask often. */
size_t dope_tag(dope_player *player, const char *name, char *text, size_t size);
/* The cover as it was in the file, or NULL. Returned with dope_still_free. */
uint8_t *dope_cover(dope_player *player, size_t *size);

/* What to play when this one ends. NULL removes it, and a new one replaces the
 * previous. Music continues on the exact sample, without a gap, if both have the same number of
 * channels and the same sample rate. Everything else is changed as with dope_open when it ends, and
 * then dope_wait_frame must be called. If the next one cannot be played, dope_error says why when it
 * is its turn. Forgotten at dope_open. 0 if it worked, otherwise -1. */
int32_t dope_next(dope_player *player, const char *address);
/* How many times it has moved on to the next one since dope_open. Increases when the new one
 * starts to be heard. At the same time dope_tag and dope_get_state switch to it, and dope_event
 * says "the next one starts". Then say what comes after it. */
int64_t dope_passed(dope_player *player);

/* Data for drawing the music, as it is heard right now: after the equalizer and night mode
 * but before the volume. bands gets band_count numbers in decibels, from -100 to 0 where 0 is a tone
 * at full scale, in steps equally wide to the ear from 30 to 16000 Hz. wave gets the latest
 * wave_count samples, left and right alternating. Either may be NULL. Returns
 * the sample rate of the audio in Hz, or 0 when there is nothing yet and when the audio is sent
 * untouched. The audio starts being saved at the first request and stops two seconds after the last.
 * Feel free to ask for every picture. */
int32_t dope_scope(dope_player *player, float *bands, int32_t band_count, float *wave, int32_t wave_count);

/* From 0 to 2, where 1 is as recorded. Above that the audio is amplified, and the peaks
 * are held down softly so that they do not clip. */
void dope_volume(dope_player *player, double volume);

#define DOPE_AUDIO 1
#define DOPE_TEXT 2
#define DOPE_SECOND_TEXT 3 /* only in dope_choose */
#define DOPE_AUTO -1
#define DOPE_OFF -2

/* An audio track or a subtitle that can be selected. */
typedef struct dope_track {
    int64_t id;
    int32_t kind; /* DOPE_AUDIO or DOPE_TEXT */
    int32_t selected, is_default, forced, hearing_impaired;
    int32_t described; /* audio description */
    int32_t second; /* shown as the second subtitle */
    char codec[20]; /* audio from MPEG is called "MP3" in layer 3, and "MPEG" in others or until it is known */
    char language[20];
    char name[128];
} dope_track;

/* Writes at most count tracks and returns how many there are. There can be more when
 * more of the stream has been read, and they can change in the middle of a live stream. Closed
 * captions in the picture (American TV) are also subtitles, with codec "CEA-608" or "CEA-708" and
 * names like "CC1" and "Service 1" when the broadcast gives none. If it does not tell which ones
 * exist, they appear when the first text arrives. */
int32_t dope_tracks(dope_player *player, dope_track *tracks, int32_t count);
/* 1 when the audio with that id from dope_tracks has Atmos, otherwise 0. For audio in the same
 * stream or file it is known when the first of it has been read, and in HLS and DASH when the
 * playlist says so. */
int32_t dope_track_atmos(dope_player *player, int64_t id);
/* Changes track without interruption. id is from dope_tracks, or DOPE_AUTO, or
 * DOPE_OFF for subtitles. Applies until the next dope_open. 0 if it worked.
 * DOPE_SECOND_TEXT shows another subtitle, at the top, until DOPE_OFF. It cannot
 * be the same as the first, and in HLS and DASH two that both belong to the
 * stream do not work. */
int32_t dope_choose(dope_player *player, int32_t kind, int64_t id);
/* Adds a subtitle of your own (SRT, WebVTT, TTML, ASS or SSA) from a file, http://
 * or https:// to what is open, until the next dope_open. Zero in the file is the
 * beginning of the film. Returns an id for dope_choose, which can be selected immediately, or -1.
 * It is read in the background. If that fails it disappears from dope_tracks, and
 * dope_error says why. An address makes one more connection while it is fetched, which an
 * account with only one may refuse. "header:Name" is sent only to the same host as
 * the film. language and name may be NULL. The language is also needed to read
 * files that are not in UTF-8. SRT, WebVTT, TTML, ASS, SSA and MicroDVD (.sub with text), which
 * counts in pictures and follows the frame rate of the film if the file does not say its own. */
int64_t dope_add_text(dope_player *player, const char *address, const char *language, const char *name);

/* 1 when a new picture should be shown now, otherwise 0. wait_ms becomes how long it is possible to
 * wait before the next call. */
int32_t dope_next_frame(dope_player *player, dope_frame *frame, int32_t *wait_ms);
/* Waits until a new picture or subtitle should be shown, or dope_overlay changes something, but at
 * most timeout_ms. 1 if one came, otherwise 0. Suits a thread of its own that tells the window to
 * redraw. The other functions can be called meanwhile. Use either this one
 * or dope_next_frame, because both take the next picture. */
int32_t dope_wait_frame(dope_player *player, int32_t timeout_ms);

/* Puts a picture of your own on top of the video and the subtitles, for example a button,
 * from the next dope_gl_draw or dope_metal_draw. id is the program's own number: the same number
 * replaces the previous one, and the lowest number is at the bottom. x and y count from the
 * upper left corner of the surface and may be outside it, and everything is in the pixels of the
 * surface. bgra is blue, green, red and coverage in one byte each, with the colors already
 * multiplied by the coverage, and stride is bytes between the rows. Everything
 * is copied during the call. NULL removes the picture. Can be called from any
 * thread, wakes dope_wait_frame, and stays through dope_open and dope_stop
 * and when nothing is playing. At most 16384 by 16384, and 8192 on Apple TV HD. Not visible in
 * dope_still. 0 when it worked, otherwise -1. */
int32_t dope_overlay(dope_player *player, int32_t id, int32_t x, int32_t y, int32_t width, int32_t height,
                     int32_t stride, const uint8_t *bgra);

void dope_get_state(dope_player *player, dope_state *state);
void dope_get_media(dope_player *player, dope_media *media);
/* size is sizeof(dope_info). */
void dope_get_info(dope_player *player, dope_info *info, size_t size);

/* How close to the limit the decoding is, on average over the last four seconds of film. Always
 * computed, and costs nothing to ask for: preferably do it every other second, from the same thread
 * as dope_get_state. Can grow at the end, so always give the size. */
#define DOPE_STRAIN_NONE 0
/* Nothing is skipped yet, but a heavier scene can be too much: load is at least 0.7, or the
 * finished pictures have almost run out several times in the last 10 s, or some became coarser. */
#define DOPE_STRAIN_NEAR 1
#define DOPE_STRAIN_SKIPPING 2 /* pictures have been skipped in the last 10 s */
typedef struct dope_load {
    /* The share of the CPU that the decoding needs to keep up with the frame rate, of the cores
     * it can use. At 1 it just fails. 0 is unknown, as in the first second of film.
     * The speed in dope_set is included. What other programs take does not show here, but in strain. */
    double load;
    double picture_ms;  /* CPU time for one picture, in all threads together */
    double interval_ms; /* the time between two pictures, as they are played */
    /* Pictures that were not seen because the decoding could not keep up, since dope_open, and in the
     * last 10 s. dropped in dope_state also counts what the one drawing did not have time for. */
    uint64_t skipped;
    int32_t skipped_lately;
    int32_t strain;     /* a DOPE_STRAIN: what the program can go by */
    int32_t cores;      /* how many cores the decoder can use */
    int32_t on_card;    /* 1 when the GPU decodes. The numbers then only cover what remains */
    /* Pictures, or fields, that were shown slightly coarser so that the decoding could keep up, in the
     * same way as skipped and skipped_lately. Only H.264 and HEVC in software. */
    uint64_t coarse;
    int32_t coarse_lately;
    int32_t reserved;
} dope_load;
/* size is sizeof(dope_load). Everything is zero when nothing is playing. */
void dope_get_load(dope_player *player, dope_load *load, size_t size);

/* Tests in the background whether the GPU can handle what is playing right now, without changing
 * anything: a couple of seconds of the stream are decoded once more on the GPU, and every picture is
 * compared pixel by pixel with that of the software. "hwdec" is never changed from here. No new
 * connection is opened.
 *
 * Called when a picture is playing, from any thread, and never waits for the GPU. Then ask
 * dope_get_try now and then, for example every other second. The answer usually takes 3 to 15 s: the
 * test waits for a picture to start from. It runs at low priority, and only when the GPU then looks
 * slow are another thirty or so pictures measured at normal priority. It is aborted when a picture
 * comes too late. dope_open, dope_stop and dope_free also abort it, and the last two
 * then wait at most a quarter of a second for it.
 *
 * 0 when the test has started or is already running, otherwise -1, and then the answer is in
 * dope_get_try.
 *
 * A driver that hangs locks neither the player nor the program, but one that crashes takes
 * the whole program with it. Therefore write on disk that a test is running before the call, and
 * remove it when the answer has come. If it is still there at the next start, the program should not
 * test again. */
int32_t dope_try_card(dope_player *player);

#define DOPE_TRY_NONE 0        /* no test of what is playing now */
#define DOPE_TRY_WORKING 1
#define DOPE_TRY_GOOD 2        /* can handle it: every picture was exactly equal, and took at most 60 % of the frame interval */
#define DOPE_TRY_SLOW 3        /* correct, but too slow. Can be due to other things running: test again another day */
#define DOPE_TRY_WRONG 4       /* the picture was not the same as in software */
#define DOPE_TRY_UNSUPPORTED 5 /* the GPU does not decode the format, or not at that size */
#define DOPE_TRY_NO_CARD 6     /* no usable GPU */
#define DOPE_TRY_NOT_NOW 7     /* did not happen or was aborted. Says nothing about the GPU: try later */
#define DOPE_TRY_NO_ANSWER 8   /* the driver does not answer. Do not test again until the program has been restarted */
/* Can grow at the end, so always give the size. */
typedef struct dope_try {
    int32_t state;      /* a DOPE_TRY. 0 again after dope_open and dope_stop */
    int32_t compared;   /* how many pictures were compared */
    /* The time between the pictures from the GPU when they were also fetched to the computer's memory.
     * When the GPU can handle it this is an upper limit: it can be faster in real playback. */
    double card_ms;
    double software_ms; /* CPU time for one picture in software, like picture_ms in dope_load */
    double interval_ms; /* the time between two pictures at normal speed. The times are 0 when unknown */
    /* The GPU and the driver with version, to remember the answer until either is changed. Empty when
     * the test did not get that far. */
    char card[128];
    char driver[128];
    char why[256];      /* why, in plain text and without address. Empty when the GPU can handle it */
} dope_try;
/* size is sizeof(dope_try). */
void dope_get_try(dope_player *player, dope_try *out, size_t size);

/* The latest error, or why it is standing still right now. Writes at most size
 * bytes, with a terminating zero, and returns the full length of the text. 0 is no error. */
size_t dope_error(dope_player *player, char *text, size_t size);

/* What the error in dope_error is due to, so that the program can choose what to say.
 * It comes from the server's response and is sometimes a guess. 0 is no error. More
 * numbers may come, so treat unknown ones as DOPE_REASON_OTHER. */
#define DOPE_REASON_FULL 1        /* the account is already used in as many places as it may be */
#define DOPE_REASON_LOGIN 2       /* the account is wrong or has expired */
#define DOPE_REASON_BLOCKED 3     /* the service refuses this channel, or does not let us in */
#define DOPE_REASON_MISSING 4     /* the channel does not exist or is not broadcasting */
#define DOPE_REASON_DOWN 5        /* the server is broken or does not accept connections */
#define DOPE_REASON_FORMAT 6      /* what arrived cannot be played. The audio may still play: see failed in dope_media */
#define DOPE_REASON_SILENT 7      /* the server answers, but nothing comes */
#define DOPE_REASON_UNREACHABLE 8 /* wrong name, or no network */
#define DOPE_REASON_INSECURE 9    /* the certificate cannot be trusted */
/* These only apply to what is being saved: */
#define DOPE_REASON_CONTAINER 10  /* the track cannot be put in the chosen format */
#define DOPE_REASON_DISK_FULL 11
#define DOPE_REASON_DISK 12       /* cannot write: no folder, no permission, or the file exists */
/* Also what is playing: */
#define DOPE_REASON_KEY 13        /* the key for what is encrypted is missing or does not fit */
#define DOPE_REASON_DENIED 14     /* a playlist leads to a protocol that "follow-schemes" does not allow */
#define DOPE_REASON_FILE 15       /* the file does not exist or may not be read */
#define DOPE_REASON_CUT 16        /* an MP4 or MKV ended before the length that it states itself */
#define DOPE_REASON_OTHER 100
int32_t dope_reason(dope_player *player);

/* Whose fault it is when the picture stands still, also in the middle of a channel that just worked.
 * 0 as long as it moves, even when the connection is gone but the buffer lasts, and when paused.
 * Short stalls pass by themselves, so preferably wait a second or so before showing it.
 * Unknown numbers mean that it cannot be known. */
#define DOPE_FAULT_CONNECTION 1 /* the viewer's connection: no network, or the name cannot be looked up */
#define DOPE_FAULT_SERVER 2     /* the server answers with errors, closes or does not accept connections */
#define DOPE_FAULT_STREAM 3     /* data arrives in time but is broken, or the channel is not being broadcast */
#define DOPE_FAULT_SLOW 4       /* too slow or silent. It cannot be known whether it is 1 or 2 */
#define DOPE_FAULT_ACCOUNT 5    /* the account is busy, wrong or refused. See dope_reason */
int32_t dope_fault(dope_player *player);

/* What the player has learned about the channel, as a short text to save and give to
 * dope_set "memory" next time. Get it before dope_open and dope_stop. Never
 * any address in it. Writes like dope_error, and 0 is nothing to save. */
size_t dope_get_memory(dope_player *player, char *text, size_t size);

/* The link (skd://...) in a stream encrypted with FairPlay, the latest one the stream has given.
 * The player does not decrypt FairPlay: Apple's own player does, and should be given the address of
 * the stream. Available as soon as the playlist has been read, also after the player has given up,
 * until the next dope_open or dope_stop. Writes like dope_error, and 0 is that there is none. It can
 * be secret, and is therefore never written in errors or events. */
size_t dope_fairplay_link(dope_player *player, char *text, size_t size);

/* The log of how the channel is doing: stalls, interruptions, uneven network, refused responses,
 * changes of quality and what the player did about it, and tracks in formats we do not
 * know ("cannot play the video: format 0xd2 (AVS2)") or that the stream has
 * only audio. Gives the next event after
 * number after, with seconds since the opening, and returns its number. 0 when there is
 * none. Start with 0. Also what happens in a conversion, even when nothing
 * is playing: the seconds then count from when it started. Never a whole address in the text. The
 * latest 200 are kept, until dope_stop. */
uint64_t dope_event(dope_player *player, uint64_t after, char *text, size_t size);

/* Drawing with OpenGL 3.0 or OpenGL ES 3.0, or later. All are called
 * in the thread where the same context is current. */
typedef struct dope_gl dope_gl;
/* Gives the address of a function in OpenGL, for example eglGetProcAddress. */
typedef void *(*dope_get_proc)(void *user, const char *name);

/* NULL if it fails. The reason is written in error, unless it is NULL. */
dope_gl *dope_gl_new(dope_get_proc get_proc, void *user, char *error, size_t size);
/* Draws the player's latest picture in the right shape with subtitles, and black around it. turned is
 * 1 when the first row should be at the top of a window, as in Qt. Afterwards no program
 * and no texture is bound, and blending, depth and scissor are off. */
void dope_gl_draw(dope_gl *gl, dope_player *player, uint32_t framebuffer, int32_t width, int32_t height,
                  int32_t turned);
/* The screen has just switched to what dope_gl_draw or dope_metal_draw drew: called directly after
 * the buffers have been swapped, as when QOpenGLWidget says frameSwapped, or in CADisplayLink. Only
 * needed for "display-rate", and only when the swap waits for the screen. If it does not, or the
 * refresh rate is wrong, the pictures are shown by their own time as usual. Any thread. */
void dope_swapped(dope_player *player);
/* 1 when the surface being drawn on accepts HDR: PQ in BT.2020, with at least ten bits per
 * color. Everything drawn then becomes PQ, also normal video and subtitles. Off
 * from the start, and then HDR is converted for a normal screen. Applies from the next
 * dope_gl_draw. Whoever turns it on must have set up the window for PQ. */
void dope_gl_hdr(dope_gl *gl, int32_t on);
/* Must be done while the context still exists. NULL is fine. */
void dope_gl_free(dope_gl *gl);

/* Copy protected with Widevine on Android. The system has the keys, decrypts and decodes, and
 * draws the picture straight into a window. It never arrives here as pixels. dopeplayer fetches the
 * license ("widevine" in dope_set) on the stream's single connection, keeps the pace and plays the
 * audio. Only encrypted streams touch Widevine. If it fails the reason is in dope_error, and then the
 * audio is not played alone either.
 *
 * The window: with dope_show_android nothing more is needed, because it lends out its window for as
 * long as needed. Otherwise the app must hand over one of its own here: window is an ANativeWindow
 * from a SurfaceView (ANativeWindow_fromSurface), not a TextureView, which often turns black, and
 * nothing else may draw in it (neither OpenGL nor lockCanvas). It applies until it is replaced. NULL
 * takes it back, and must be done in surfaceDestroyed. After 1 the previous one is no longer used. 0 if
 * the system did not release it in five seconds. May be set at any time, and means nothing for what is
 * not encrypted. If the window is missing, dope_error says so after one and a half seconds. After a
 * change the picture comes at the next key frame.
 *
 * This does not work while it plays, and is refused:
 * - Picture settings ("brightness" to "rotate" in dope_set): -1. Those already set do nothing.
 *   The app gives the window the right shape itself, with aspect_w and aspect_h in dope_get_media.
 * - dope_still gives NULL. dope_next_frame or dope_wait_frame must be called as usual, because that is
 *   when the picture is shown in the window, but dope_next_frame never gives a picture and
 *   dope_gl_draw has nothing to draw. dope_show_android handles that itself. Overlays and subtitles are
 *   not drawn: put the app's own in a view on top.
 * - Recording, also one already running: "the picture is copy protected: it can only be shown".
 *   dope_record_open and dope_look never decrypt Widevine.
 * - "timeshift-folder": it is saved only in memory, encrypted as it came, and dope_event says so.
 * dope_show_black and dope_show_pause take back the window, and the picture returns at the next key
 * frame.
 *
 * On other systems nothing is done with the window, and it is reported that Widevine is not supported. */
int32_t dope_protected_window(dope_player *player, void *window);

/* Shows the picture on a thread of its own in the player, so that the program is never in the way: it
 * waits for the next picture, draws and swaps buffers itself. For a program in for example Python,
 * where a drawing loop of its own waits for the lock of the language. While a dope_show has the player,
 * nobody may call dope_wait_frame, dope_next_frame, dope_gl_draw or dope_swapped for it. All calls may
 * come from any thread. Whoever holds the context's own lock (CGLLockContext) must not
 * call dope_show_player, dope_show_pause or dope_show_free, which wait for the drawing. */
typedef struct dope_show dope_show;
/* Linux and Windows: the player draws in the program's window, which nothing else may draw in. On Linux
 * it is with OpenGL. On Windows it is with Direct3D 11, and with OpenGL if that does not work: the player
 * changes by itself, and dope_event says which one it is. The environment variable DOPE_OPENGL makes it
 * draw with OpenGL from the start. It gives NULL if it fails, and the reason is written in error, unless it is NULL.
 * window is a window in X11. display is the name of the display, or NULL for the default: the player
 * has its own connection to it. surface is a wl_surface of display, a wl_display that lives longer
 * than dope_show, or NULL when the player should find it out itself (requires Wayland 1.23). hwnd is an
 * HWND, and the call must be made in the window's own thread. */
#ifdef __ANDROID__
/* Android. window is an ANativeWindow, as given by ANativeWindow_fromSurface. The app keeps it alive
 * until dope_show_window has replaced it or dope_show_free is finished, and releases it with 0 in
 * surfaceDestroyed. Nothing else may draw in it. The rest as for Linux. */
dope_show *dope_show_android(void *window, char *error, size_t size);
#elif defined(__linux__)
dope_show *dope_show_x11(const char *display, uint64_t window, char *error, size_t size);
dope_show *dope_show_wayland(void *display, void *surface, char *error, size_t size);
#endif
#ifdef _WIN32
dope_show *dope_show_windows(void *hwnd, char *error, size_t size);
#endif
#ifdef __APPLE__
/* macOS. context is an NSOpenGLContext that the program has made and set on its view. The program
 * handles setView and update, in the window's thread and with CGLLockContext and dope_show_lock taken
 * in that order. The swap does not wait for the screen. NULL if it fails. The reason is written in
 * error, unless it is NULL. */
dope_show *dope_show_mac(const void *context, char *error, size_t size);
/* macOS, with Metal instead of OpenGL: the picture is handed over in advance with its time, and shown
 * in dope_show_numbers counts when it was seen. layer is a CAMetalLayer that the program has in its
 * view, and that nothing else draws in. NULL directly if it fails, as without a GPU with Metal. The
 * reason is written in error, and then dope_show_mac can be used instead. If it breaks later, running
 * becomes 0: then release it and start over with one or the other.
 *
 * In the main thread: this one, dope_show_free, and dope_show_window with a new layer.
 * In any thread: everything else.
 * - The player sets the layer's device, format, color space, number of surfaces and drawableSize. The
 *   program touches none of it, nor presentsWithTransaction. Position and contentsScale are the view's.
 * - New size, full screen or a screen with another scale: dope_show_size with width and height in
 *   the pixels of the screen, when the view has changed. framebuffer and turned are not used. Until the
 *   next picture is drawn the system stretches the previous one.
 * - If the view is moved with its layer to another window or another screen nothing more is needed.
 * - If the view gets a new layer: dope_show_window(show, (uint64_t)layer, ...). Before that the
 *   old one is released with 0, or it is replaced directly. 0 also if it is not a CAMetalLayer.
 * - If the window is hidden or the screen sleeps the picture stands still, and the film goes on. Call
 *   dope_show_redraw when the window is visible again, otherwise it can take another second.
 * - dope_show_lock is not needed: the thread never touches the view or the window. Holding the lock
 *   does no harm. After dope_show_pause a picture that is already handed over can appear for a few more
 *   hundredths of a second.
 * - A hidden window never makes dope_show_free, dope_show_player or dope_show_pause wait. But
 *   the player can hold on to the old layer for up to one more second, without touching it. */
dope_show *dope_show_metal(const void *layer, char *error, size_t size);
#endif
/* The player to show, or NULL for black. The previous one is no longer used after the call, and may
 * then be released. A player belongs to at most one dope_show. */
void dope_show_player(dope_show *show, dope_player *player);
/* Changes window while the film is running: a number in X11, a wl_surface or an HWND. 0 releases the
 * current one, and must be done before a window (in Wayland its surface) disappears or is recreated.
 * After 1 the previous one is no longer used. After 0 the thread did not manage to release it in
 * timeout_ms, but does so as soon as it can. On Windows, called in the window's own thread. Not needed
 * on a Mac, except for a new layer with dope_show_metal. */
int32_t dope_show_window(dope_show *show, uint64_t window, int32_t timeout_ms);
/* The size in the pixels of the screen, and framebuffer and turned as in dope_gl_draw. Nothing is drawn
 * before the first call. Never waits for the drawing, which redraws when something changed. */
void dope_show_size(dope_show *show, uint32_t framebuffer, int32_t width, int32_t height, int32_t turned);
/* Redraws, as after update or dope_set. Never waits for the drawing. */
void dope_show_redraw(dope_show *show);
/* 1 when the screen the window is on can show HDR. Films in HDR then go there as HDR, and everything
 * else is shown as usual: the player switches between the films itself. 0 from the start: HDR is
 * converted to a normal picture, and it is also converted when HDR does not work. Any thread.
 * - dope_show_metal: 1 when the screen's maximumPotentialExtendedDynamicRangeColorComponentValue is above
 *   1, and must be said again when the window changes screen. The layer is changed in the main thread
 *   through its main queue, so the run loop must be running. Until it does so the picture is converted as
 *   before.
 * - dope_show_wayland: may always be 1. The player itself asks the server whether the screen is in HDR,
 *   and follows when the window is moved. The program must not have a wp_color_management_surface_v1 of
 *   its own on the surface, because then the server breaks the connection. Qt has none unless the window
 *   has been given a color space in its QSurfaceFormat.
 * - dope_show_windows: can always be 1. The player itself sees whether the window's screen is in HDR mode,
 *   and follows when it changes or the window is moved. The picture is placed with DirectComposition on
 *   top of the window's own surface and behind its child windows, so the program must not have anything
 *   of its own there. Requires Windows 10 1709, and WGL_NV_DX_interop2 when
 *   the player draws with OpenGL. If it fails the picture is
 *   converted as before.
 * - dope_show_android: 1 when Display.getHdrCapabilities() has HDR10. Requires Android 9.
 * - Makes no difference with dope_show_x11, because X11 has no HDR, nor with dope_show_mac. */
void dope_show_hdr(dope_show *show, int32_t on);
/* 1 shows black while the player goes on, 0 shows the picture again. */
void dope_show_black(dope_show *show, int32_t on);
/* After 1 nothing is drawn until dope_show_resume, so that the window can be changed and the view
 * released. The film goes on. 0 if the picture being drawn was not finished in timeout_ms, and then
 * nothing is paused. Every pause that gave 1 needs its own dope_show_resume. */
int32_t dope_show_pause(dope_show *show, int32_t timeout_ms);
void dope_show_resume(dope_show *show);
/* How the showing is going. The times from longest_ms and down are for the picture that came longest
 * after the previous one since the last request, and show what it waited for. */
typedef struct {
    uint64_t shown;    /* new pictures that have been shown. With dope_show_metal those that have really been seen */
    uint64_t drawn;    /* everything that has been drawn, also redraws and black */
    double waiting_ms; /* how long a picture has been waiting to be shown, as during a pause. 0 is none */
    double longest_ms; /* the longest time between two pictures, also when the player itself stood still */
    double late_ms;    /* the thread was woken this much too late */
    double lock_ms;    /* the wait for the context's lock */
    double draw_ms;
    double swap_ms;    /* including the wait for dope_show_lock, or for a free surface with dope_show_metal */
    double upload_ms;  /* the part of draw_ms that put the picture on the GPU. 0 when nothing had to be put there */
    int32_t running;   /* 0 when the thread has ended because of an error, or when nothing could be shown for 5 s */
    int32_t hdr;       /* 1 when the picture on the screen now was handed to the system as HDR. 0 when the film is not
                        * in HDR, when it is converted to a normal picture, and for copy-protected pictures that the
                        * system itself shows. The system can still make it darker than the film wants */
} dope_show_numbers;
/* size is sizeof(dope_show_numbers). */
void dope_show_get(dope_show *show, dope_show_numbers *numbers, size_t size);
/* Waits until the thread has ended. Must be done in the window's thread, while the context still
 * exists. NULL is fine. */
void dope_show_free(dope_show *show);
/* A lock for all contexts in the program, which the player takes around every buffer swap. The program
 * takes it around update, setView and clearDrawable. 1 when it was taken, 0 when timeout_ms ran out.
 * Below zero waits forever. Must not be taken twice by the same thread. */
int32_t dope_show_lock(int32_t timeout_ms);
void dope_show_unlock(void);

#ifdef __APPLE__
/* Drawing with Metal on macOS, iOS and tvOS. All calls from one thread at a time. */
typedef struct dope_metal dope_metal;
/* device is an id<MTLDevice>, or NULL for the system's own. NULL if it
 * fails. The reason is written in error, unless it is NULL. */
dope_metal *dope_metal_new(const void *device, char *error, size_t size);
/* Draws the player's latest picture in the right shape with subtitles in a CAMetalLayer,
 * with black around it and what comes from dope_overlay on top, and shows it. The size is in the pixels
 * of the screen. The layer's format, color space and drawableSize are set here. 1 if it was drawn, 0 if
 * the layer has no free surface (as in the background), -1 on error. */
int32_t dope_metal_draw(dope_metal *metal, dope_player *player, const void *layer, int32_t width, int32_t height);
/* The player's latest picture as a CVPixelBufferRef, without subtitles, or NULL.
 * The caller releases it. Works in the background, because the GPU is not
 * used. For picture in picture. */
const void *dope_copy_pixels(dope_player *player);
/* 1 when the screen can show HDR. Pictures in HDR then go there as PQ, and everything else
 * is shown as usual. 0 from the start: HDR is converted to a normal picture. */
void dope_metal_hdr(dope_metal *metal, int32_t on);
void dope_metal_free(dope_metal *metal);
#endif

#ifdef __cplusplus
}
#endif
#endif
