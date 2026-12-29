/* dopeplayer: en spelare att bygga in i andra program.
 *
 * Alla funktioner får anropas från vilken tråd som helst, utom dope_free, som
 * ska vara det sista. Texter är UTF-8. Adresser innehåller ofta lösenord och
 * visas aldrig i de fel som kommer härifrån.
 *
 * Program i C på Linux som använder https bör ignorera SIGPIPE. Python gör det
 * redan. På iOS och tvOS ska appen själv starta sin AVAudioSession, och pausa
 * när den avbryts. På Android krävs dope_set_tls för https. Se också
 * docs/plattformar.md.
 *
 * Så här används den:
 *     dope_player *p = dope_new(NULL);
 *     dope_open(p, "http://...");
 *     om och om igen, efter wait ms:
 *         if (dope_next_frame(p, &frame, &wait) == 1) rita frame;
 *     dope_free(p);
 *
 * Adressen kan vara en fil, http://, https://, rtsp://, rtsps://, rtmp://, rtmps://, srt://,
 * udp://@grupp:port eller rtp://@grupp:port (MPEG-TS). En grupp kan begränsas till en
 * avsändare: udp://avsändare@grupp:port. Med proxy nekas udp, rtp och srt.
 */
#ifndef DOPEPLAYER_H
#define DOPEPLAYER_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Ökar när något här ändras så att gamla program slutar fungera. */
#define DOPE_API 1

typedef struct dope_player dope_player;

/* En bild i tre plan: ljusstyrka, blått och rött. Färgerna har halva
 * storleken åt båda håll. Pekarna gäller tills nästa dope_next_frame,
 * dope_wait_frame, dope_open, dope_stop eller dope_free. */
typedef struct dope_frame {
    const uint8_t *plane[3];
    int32_t stride[3];
    int32_t width, height;
    /* Bildens form på skärmen, till exempel 16 och 9. */
    int32_t aspect_w, aspect_h;
    /* 601 eller 709: hur färgerna räknas om till RGB. */
    int32_t matrix;
    /* 1 om något i bilden gick förlorat på vägen. */
    int32_t damaged;
} dope_frame;

typedef struct dope_state {
    /* Sekunder. Under noll när det inte är känt. */
    double position, duration;
    int32_t open, paused, can_seek, ended;
    /* Från öppning till första bilden, i ms. Under noll innan den har visats. */
    int32_t first_frame_ms;
    /* shown släpptes fram i tid. dropped hann inte synas: för sena, eller bytta mot nästa
     * innan dope_gl_draw eller dope_metal_draw hann rita dem. */
    uint64_t shown, dropped, damaged, stalls, reconnects;
} dope_state;

/* Vad som spelas. Noll är okänt, och storleken kan ändras mitt i en sändning. */
typedef struct dope_media {
    int32_t has_video, has_audio; /* has_video är 1 också för en bild som inte går att avkoda */
    int32_t waiting; /* står still för att data saknas */
    int32_t failed;  /* har gett upp: varför står i dope_error */
    int32_t width, height;
    int32_t aspect_w, aspect_h;
    int32_t rate_num, rate_den; /* bilder per sekund */
    int32_t interlaced;
    int32_t channels, sample_rate;
    int32_t hdr; /* 0 vanlig bild, 1 PQ (HDR10), 2 HLG */
    double buffered; /* sekunder som är lästa men inte spelade */
    char video_codec[20];
} dope_media;

/* Mått på det som spelas just nu. Kan växa i slutet, så ge alltid storleken. */
typedef struct dope_info {
    /* Så många sekunder efter sitt ljud visades den senaste bilden. Under noll är
     * före. "audio-delay" räknas inte in. NAN när det inte är känt: i paus, utan
     * ljud eller utan bild. */
    double av_sync;
    int64_t video_bitrate; /* bitar per sekund, mätt på cirka 4 s. 0 är okänt */
    int64_t net_speed;     /* bytes per sekund från nätet, mätt på 2 s. 0 för filer */
    /* "MPEG-TS", "Matroska", "MP4", "HLS", "DASH", "RTSP" med flera. Tom är okänd. */
    char container[20];
    int32_t reserved;
    /* Den senaste bilden, så som den kom. Noll är okänt, och allt är noll innan den första.
     * Säger strömmen inget om sina färger står här det som spelaren antar och visar. */
    int32_t depth;      /* bitar per punkt: 8, 10 eller 12 */
    int32_t sampling;   /* färgens täthet: 420, 422, 444, eller 400 för svartvitt */
    int32_t matrix;     /* 601, 709, 2020, eller DOPE_MATRIX_RGB och DOPE_MATRIX_DOLBY */
    int32_t primaries;  /* 709, 2020 eller DOPE_PRIMARIES_P3. 601 räknas som 709 */
    int32_t transfer;   /* ett DOPE_TRANSFER */
    int32_t range;      /* DOPE_RANGE_LIMITED (16 till 235) eller DOPE_RANGE_FULL (0 till 255) */
    int32_t dolby_vision; /* profilen när den senaste bilden har Dolby Vision: 5, 7 eller 8. Annars 0 */
    int32_t atmos;      /* 1 när ljudet som spelas har Atmos. Kanalerna spelas, och objekten
                         * bara när ljudet skickas orört till en förstärkare ("passthrough") */
    /* Hur strömmen är låst: DOPE_SYSTEM-bitar, för samma ström kan gå att öppna med flera.
     * 0 är olåst eller okänt. Står kvar efter ett fel, så att programmet kan skriva sin egen
     * text om vilket skydd det var. Här öppnas det som går med nycklar (ClearKey), och på Android
     * Widevine genom systemet, se dope_protected_window. */
    int32_t protection;
    int32_t license;      /* hur det gick att få en nyckel från licensservern: ett DOPE_LICENSE */
    int32_t license_code; /* HTTP-koden när license är DOPE_LICENSE_REFUSED, annars 0 */
    int32_t reserved2;
    /* Widevines nivå på enheten, när den används: "L1" (skyddat ända till skärmen) eller "L3"
     * (programvara). Systemet väljer, och tjänsten ger ofta bara låg upplösning till L3. Annars tom. */
    char protection_level[8];
} dope_info;

#define DOPE_SYSTEM_CLEARKEY 1
#define DOPE_SYSTEM_WIDEVINE 2
#define DOPE_SYSTEM_PLAYREADY 4
#define DOPE_SYSTEM_FAIRPLAY 8
#define DOPE_SYSTEM_UNKNOWN 16
#define DOPE_SYSTEM_COMMON 32     /* låst, och bara nycklarnas namn är kända */

#define DOPE_LICENSE_NONE 0       /* ingen har behövts, eller så finns det ingen att fråga */
#define DOPE_LICENSE_GRANTED 1
#define DOPE_LICENSE_UNREADABLE 2 /* licensraden i "clearkey" eller "widevine" ber om något som inte stöds */
#define DOPE_LICENSE_REFUSED 3    /* servern nekade */
#define DOPE_LICENSE_SILENT 4     /* servern gick inte att nå. dope_reason är då nätets orsak */
#define DOPE_LICENSE_WRONG 5      /* svaret var ingen licens */
#define DOPE_LICENSE_MISSING 6    /* svaret saknade nyckeln */
#define DOPE_LICENSE_UNSUPPORTED 7 /* enheten har inget Widevine som går att använda */
#define DOPE_LICENSE_FORBIDDEN 8  /* det finns en att fråga, men "license" tillåter det inte */

#define DOPE_MATRIX_RGB 1
#define DOPE_MATRIX_DOLBY 2 /* Dolby Vision profil 5. De andra profilerna har bilden i 2020 */
#define DOPE_PRIMARIES_P3 3
#define DOPE_TRANSFER_SDR 1
#define DOPE_TRANSFER_PQ 2  /* HDR10 */
#define DOPE_TRANSFER_HLG 3
#define DOPE_RANGE_LIMITED 1
#define DOPE_RANGE_FULL 2

int32_t dope_api(void);

/* device är ett namn på ett ljudkort, eller NULL för det vanliga. Namnet är
 * det som dope_outputs ger som id: ett namn i ALSA, ett id i Windows, ett UID på
 * macOS. På Android ett nummer från AudioDeviceInfo. */
dope_player *dope_new(const char *device);
/* Kommer tillbaka när förbindelsen är stängd. NULL går bra. */
void dope_free(dope_player *player);

/* Gäller från nästa dope_open. Namn: "user-agent", "max-bitrate" i bitar per
 * sekund, eller "header:Namn" för en egen rad. Tomt värde tar bort.
 * "max-height": högsta höjden på bilden i HLS och DASH, till exempel 720. Är alla högre
 * tas den lättaste. Säger listan ingen höjd läses den ur strömmen. Gäller tillsammans med
 * "max-bitrate".
 * "reconnect": "no" säger det första felet direkt, med dope_error, i stället för att
 * spelaren kopplar om själv. Det som redan har kommit spelas klart. "yes" är det vanliga.
 * En inloggning i adressen (http://namn:lösenord@dator/...) och raderna Authorization och
 * Cookie skickas bara till den datorn, aldrig vidare till en annan.
 * "proxy": http://namn:lösenord@dator:port, som allt på nätet då går genom.
 * Svarar den inte blir det ett fel, aldrig en väg förbi. "tls-ca-file": en fil
 * med utfärdare att lita på i stället för systemets. "tls-verify": "no" godtar
 * alla certifikat, "yes" är det vanliga.
 * "clearkey": nycklar användaren har fått till en krypterad kanal eller film,
 * som "kid:nyckel" med hexsiffror, flera med komma mellan, eller som JSON. Samma
 * som "license_key" i KODIPROP. Det kan också vara en licensserver som ger nycklarna, enligt
 * W3C:s format för ClearKey: bara adressen, Kodis "adress|rubriker|kropp|svar" eller Kodis
 * "drm" och "drm_legacy" för org.w3.clearkey. Rubrikerna skickas bara till den adressen. Utan
 * något här frågas den server som strömmen själv anger, om den gör det. De gäller tills de
 * byts eller töms, och syns aldrig i felmeddelanden. Hur det gick står i dope_get_info.
 * "widevine": licensservern för det som är låst med Widevine, som "adress|rubriker" eller Kodis
 * "drm" och "drm_legacy" för com.widevine.alpha. Rubrikerna skickas bara till den adressen. Tomt
 * är den server som strömmen själv anger, utan rubriker. Används bara på Android, där systemet har
 * nycklarna: se dope_protected_window. Går att sätta överallt. Gäller från nästa dope_open.
 * "header:Namn" når bara en licensserver som är strömmens egen (samma protokoll, dator och port), så
 * det som en annan behöver får stå på raden i "clearkey" eller "widevine". User-Agent når alla.
 * "license": vem som får frågas efter nycklar. "stream" är det vanliga: servern i "clearkey"
 * eller "widevine", och annars den som strömmen själv anger. "given" är bara den angivna, aldrig en
 * som strömmen anger. "no" är ingen alls. Nycklar som står i "clearkey" fungerar alltid. En
 * KODIPROP-rad i strömmens egen lista läses aldrig. Frågan går genom "proxy" som allt annat. Gäller
 * uppspelning, inspelning, "timeshift", ljud från en egen adress, dope_look och dope_picture.
 * Finns det en server som inte får frågas är license i dope_get_info DOPE_LICENSE_FORBIDDEN. Nycklar till HLS med AES-128
 * hör till strömmen och hämtas ändå.
 * "timeshift": så många MB av en sändning som sparas, så att den går att pausa
 * länge och spola i: se dope_get_window. 0 är av, och det vanliga. 8 Mbit/s är 60 MB
 * i minuten. Högst 8192 i minnet, som är det vanliga. Det är samma enda
 * förbindelse, även för HLS och DASH, som annars bara har fönstret i sin lista.
 * "timeshift-folder": en mapp som finns, där det sparas i stället för i minnet. Sätts
 * före "timeshift", som då får vara större. Filerna försvinner när kanalen stängs,
 * också om programmet kraschar. Går det inte att skriva sparas mindre, och
 * dope_event säger det. Tomt är minnet.
 * "timeshift-minutes": så många minuter som mest, från 1. Tomt är utan gräns.
 * "audio-address": ljudet till bilden, från en egen adress och med samma tider, som
 * yt-dlp ger. Det får en egen förbindelse. "audio-header:Namn" är en rad som bara
 * skickas dit, även User-Agent. "header:Namn" gäller då bara bilden. Bryts ljudet
 * går bilden vidare, och dope_event säger det. Bilden bestämmer hur långt det är. Sparas
 * inte med "timeshift". Gäller bara nästa dope_open eller dope_record_open.
 * "memory": det dope_get_memory gav förra gången samma kanal spelades. Gäller bara
 * nästa dope_open.
 * "start": så många sekunder in i filmen börjar nästa dope_open, i stället för att öppna
 * och sedan spola. Den första bilden är den som syns då. Tomt eller 0 är från början. Går det
 * inte att spola, eller är det en sändning, börjar det som vanligt. Gäller bara nästa.
 * "follow-schemes": protokollen som får följas när svaret bara är en lista som pekar
 * vidare (M3U, PLS, ASX), med komma mellan. Tomt är "http,https". Spelaren kan också
 * rtsp, rtsps, rtmp, rtmps, srt, udp och rtp. Nekas adressen ger dope_reason
 * DOPE_REASON_DENIED. Adressen som ges till dope_open gäller alltid. Gäller från nästa.
 * "rtsp-transport": "tcp" är på samma förbindelse, "udp" är vid sidan om. "auto" eller
 * tomt är TCP, och UDP när servern inte kan det. Krypterat och genom en proxy går bara TCP.
 * "relay": "yes" när adressen är en server i den egna appen, som själv hämtar från
 * tjänsten. Då får den vara tyst i en minut innan spelaren kopplar om, för det är
 * tjänsten bakom som är tyst. "no" är det vanliga. Gäller från nästa dope_open.
 * "relay-reason": ett DOPE_REASON när tjänsten bakom en sådan server har brutit, och 0
 * när den är tillbaka. dope_reason, dope_error och dope_fault säger då det. Gäller
 * genast, och glöms vid nästa dope_open.
 * "max-behind": så många sekunder efter sändningen som mest, från 0 till 30, och
 * tomt är 30. Spelaren ligger så nära som kanalen tål. Den lägger sig sakta längre
 * efter när bilden har stannat, eller nästan, och närmare igen när det har varit
 * lugnt länge. "memory" bär det till nästa gång. Gäller genast.
 * Gäller genast, och för alla kanaler: "audio-language" och "text-language",
 * i den ordning språken önskas, till exempel "swe,eng". Utan text-language
 * visas bara undertexter som är märkta som nödvändiga. "text-forced": "yes" väljer bara
 * sådana av sig själv, också med text-language: ett helt spår med märket, annars de
 * bilder i PGS och VobSub som har det. Ett spår från dope_choose visas helt. DVB och
 * text-tv har inget sådant märke. "no" är det vanliga. "deinterlace": "auto"
 * gör sammanflätad bild till dubbelt så många hela bilder, och är det vanliga ("yes"
 * är samma sak). "always" gör det också när strömmen säger att bilden redan är hel, för
 * sändare som säger fel. "no" är av.
 * "hwdec": "auto" avkodar på grafikkortet när det går, "yes" också när drivrutinen
 * räknar på processorn, och "no" är det vanliga. Gäller från nästa kanal.
 * "direct" är som "auto", men dope_gl_draw ritar bilden direkt ur kortets minne
 * när OpenGL kan det. Annars går den genom datorns minne som med "auto".
 * Programvaran tar alltid över när kortet inte klarar något, och dope_event säger
 * vilken väg det blev och varför.
 * "video-memory": så många MB som bilderna i programvarans avkodare får ta, från 64 till
 * 65536. Tomt är 3072, och 768 på iOS, tvOS och Android. 4K ryms i båda, och 8K i det första. Blir
 * det trångt avkodas färre bilder samtidigt. Ryms bilden ändå inte säger dope_error det, med
 * DOPE_REASON_FORMAT, och ljudet går vidare. Gäller från nästa kanal.
 * Ljudet, som ändras medan det spelar: "audio-output" är ett id från
 * dope_outputs, och tomt är systemets val. Försvinner utgången spelar den
 * vanliga så länge, och dope_error säger det. "audio-channels": "auto" ger så
 * många kanaler som utgången har, "stereo" blandar ned och "surround" skickar 5.1
 * eller 7.1 även om utgången säger sig ha två. "loudness": "yes" gör kanaler lika
 * starka med det sändaren säger om sitt ljud, "no" är det vanliga.
 * "audio-compression": sändarens utjämning av starkt och svagt, "yes" eller
 * "no". Tomt är det vanliga: på i Dolby, och i AAC när loudness är på.
 * "passthrough": ljud som skickas orört till en förstärkare över HDMI eller S/PDIF,
 * med komma mellan: "ac3", "eac3", "dts" (bara kärnan), "dts-hd" och "truehd". Tomt är
 * det vanliga. Går det inte avkodas ljudet i stället, utan uppehåll, och dope_event
 * säger vilket det blev och varför. Volym noll tystar, men annars styr förstärkaren
 * hur starkt det är. Med en annan fart än 1 avkodas det så länge. Finns i Linux, och oprovat i Windows.
 * "speed": farten, från 0.25 till 4, med samma tonhöjd. "audio-delay" och
 * "text-delay": så många sekunder senare än i filen, under noll är tidigare. Ljudet
 * går att flytta 10 s och texten 60 s. Talen skrivs med punkt.
 * Det lyssnaren gör med ljudet, genast och utan knäppar, bara i den här spelaren.
 * "equalizer": tio tal i decibel med komma mellan, från -12 till 12, för 31, 62, 125,
 * 250, 500, 1000, 2000, 4000, 8000 och 16000 Hz. Tomt är av. "night-mode": "yes"
 * sänker det som är starkt, så att det går att lyssna lågt. "replaygain": "track"
 * gör låtar lika starka med det som står i filerna, "album" hela album, och "no" är
 * det vanliga. Inget av det rör ljud som skickas orört till en förstärkare.
 * "video": "no" spelar bara ljudet, från nästa dope_open och dope_next. Bilden avkodas
 * aldrig, och hämtas inte när den ligger för sig (HLS, DASH och RTSP). Då finns bara
 * ljudet på det språk som önskas. "yes" är det vanliga.
 * Undertexternas utseende, genast: "text-size" från 0.25 till 4 gånger den vanliga
 * storleken. "text-position" från 0 (överst) till 100 (underst), för det som inte
 * redan har en egen plats. "text-color" och "text-background" som #RRGGBB, eller
 * #AARRGGBB där AA är hur mycket den täcker, för text utan egna färger. Bilder, som
 * i DVD och DVB, går bara att flytta.
 * Hur dope_gl_draw, dope_metal_draw och dope_still visar bilden, från nästa gång den ritas:
 * "brightness", "contrast", "saturation" och "gamma" från -100 till 100, där 0
 * inte ändrar något. "aspect": bildens form som "16:9" eller ett tal, "stretch"
 * fyller fönstret. "zoom": ett tal från 0.1 till 10, eller "fill" så att inget
 * svart syns. "crop": "vänster,överkant,bredd,höjd" i bildens egna punkter.
 * "rotate": "90", "180" eller "270" medurs, utöver det som filen själv säger.
 * "display-rate": skärmens bildfrekvens i Hz, från 10 till 1000. Bilderna läggs då efter
 * skärmens byten, om programmet anropar dope_swapped. Tomt eller 0 är av, det vanliga.
 * "display-adapt": "yes" låter farten ändras upp till 0,2 %, med samma tonhöjd, så att till
 * exempel 23,976 går precis jämnt upp i 24 Hz. "no" är det vanliga. Gäller genast.
 * "visualizer": ritar musiken i dope_gl_draw och dope_metal_draw när det inte finns någon bild: "bars" (staplar),
 * "freqs" (samma som kurva), "wave" (ljudvågen), "spectrum" (toner över tiden) eller
 * "scope" (vänster mot höger). dope_wait_frame ger då 1 ungefär 30 gånger i sekunden. "no"
 * är det vanliga. "visualizer-color": färgen, som #RRGGBB. Gäller genast.
 * "sharpen": skärpa från 0 (av, det vanliga) till 3, där 1 är måttligt. Inte i
 * dope_still. "tone-mapping": hur HDR trycks ihop på en vanlig skärm: "auto" (det
 * vanliga, just nu samma som "bt.2390"), "bt.2390", "clip", "mobius", "reinhard" eller
 * "hable". "target-peak": så ljust är skärmens vita, från 50 till 2000 cd/m². "auto" är
 * 203. De två gör inget med vanlig bild, eller efter dope_gl_hdr. Med dope_metal_hdr och dope_show_hdr gäller de när skärmen inte visar HDR.
 * Tomt värde är som vanligt. dope_still följer inte zoom och stretch.
 * 0 om det gick, annars -1. */
int32_t dope_set(dope_player *player, const char *name, const char *value);

/* En ljudutgång på datorn. */
typedef struct dope_output {
    int32_t channels; /* noll är okänt */
    int32_t is_default;
    char id[256];
    char name[128];
} dope_output;
/* Skriver högst count utgångar och ger hur många som finns. Kan ta upp till en
 * sekund om systemets ljudserver inte svarar. Behöver ingen spelare. På iOS, tvOS
 * och Android väljer systemet, och då finns bara en. */
int32_t dope_outputs(dope_output *outputs, int32_t count);

/* Låter programmet självt sköta krypteringen för https. Krävs på Android, där
 * den bara går att nå från Java: där motsvarar varje session en SSLEngine.
 * Biblioteket sköter nätet, tidsgränserna och avbrotten.
 *
 * wrap låser in data (som får vara NULL när size är 0) och unwrap låser upp.
 * Båda skriver till out, som rymmer minst 64 kB, och säger hur mycket de tog och
 * skrev. unwrap tar en post i taget och får inte spara något upplåst. Svaret är vad sessionen behöver härnäst. wrap utan data anropas först,
 * och så länge svaret är DOPE_TLS_WRITE. DOPE_TLS_READ utan att något togs
 * betyder att mer måste komma från servern. DOPE_TLS_READY: uppkopplingen är
 * klar och certifikatet godkänt. Efter ett fel anropas error och sedan close. */
#define DOPE_TLS_READY 0
#define DOPE_TLS_READ 1
#define DOPE_TLS_WRITE 2
#define DOPE_TLS_CLOSED 3
#define DOPE_TLS_FAILED -1
typedef int32_t (*dope_tls_step)(void *session, const uint8_t *data, size_t size, size_t *taken,
                                 uint8_t *out, size_t room, size_t *made);
typedef struct dope_tls {
    void *user;
    /* En ny session mot host, eller NULL. verify är 0 efter "tls-verify" "no",
     * och ca_file är från "tls-ca-file", eller NULL för systemets utfärdare.
     * Är verify 1 ska både utfärdare och namn (eller IP-adress) kontrolleras. */
    void *(*open)(void *user, const char *host, int32_t verify, const char *ca_file);
    dope_tls_step wrap, unwrap;
    /* Varför det inte gick. Skriver som dope_error. */
    size_t (*error)(void *session, char *text, size_t size);
    void (*close)(void *session);
} dope_tls;
/* Gäller från nästa dope_open. Kopieras, men user ska finnas kvar tills
 * dope_free. Anropen kommer från bibliotekets trådar, för en session i taget från
 * en tråd. NULL ger systemets kryptering igen. 0 om det gick, annars -1. */
int32_t dope_set_tls(dope_player *player, const dope_tls *tls);

/* En mapp med egna typsnitt för undertexterna (ttf, otf, ttc), som används före
 * systemets. Gäller hela programmet, från nästa dope_gl_new. NULL tar bort den.
 * 0 om det finns något typsnitt där, annars -1. */
int32_t dope_font_folder(const char *folder);

/* En fil eller adress. Byter kanal om något redan spelas: den gamla
 * förbindelsen stängs alltid först. 0 om det gick, annars -1. Fel som kommer
 * senare syns i dope_error. */
int32_t dope_open(dope_player *player, const char *address);
void dope_stop(dope_player *player);

void dope_pause(dope_player *player, int32_t paused);
/* 0 om det gick, annars -1. */
int32_t dope_seek(dope_player *player, double seconds);
/* Pausar och visar nästa bild, eller den förra när forward är 0. Den förra
 * kräver att det går att spola. Bilden kommer som andra, genom dope_next_frame
 * eller dope_wait_frame. 0 om det gick, annars -1. */
int32_t dope_step(dope_player *player, int32_t forward);
/* Spelar om och om igen mellan två tider, i sekunder. Är to under noll gäller
 * slutet, och är from under noll slutar det. Hoppar inte till from genast. Gäller
 * tills nästa dope_open. 0 om det gick, annars -1. */
int32_t dope_repeat(dope_player *player, double from, double to);

/* Ett kapitel, i sekunder. end är under noll när det inte är känt. */
typedef struct dope_chapter {
    double start, end;
    char title[240];
} dope_chapter;
/* Skriver högst count kapitel, i ordning, och ger hur många som finns. */
int32_t dope_chapters(dope_player *player, dope_chapter *chapters, int32_t count);

/* Bilden som visas, som en PNG i minnet i rätt form och vridning, med
 * undertexter om text är 1. NULL om det inte finns någon. Tar en stund, så gör det
 * gärna i en egen tråd. Lämnas tillbaka med dope_still_free. */
uint8_t *dope_still(dope_player *player, int32_t text, size_t *size);
/* NULL går bra. size är den från dope_still. */
void dope_still_free(uint8_t *png, size_t size);

/* Från och till vilken tid en sändning går att spola, i samma sekunder som
 * position. Fönstret flyttar sig hela tiden. 1 om det finns ett, annars 0. */
int32_t dope_get_window(dope_player *player, double *from, double *to);
/* Den tidigaste och senaste tiden som redan är hämtad, så att den går att visa
 * utan nätet: allt som är sparat med "timeshift", annars det spelaren har i
 * förväg. 1 om det finns något, annars 0. */
int32_t dope_get_buffer(dope_player *player, double *from, double *to);

/* Spelar in det som spelas till en ny fil, utan omkodning och ur samma förbindelse.
 * Slutar namnet på .mp4 eller .mkv blir det en sådan, och annars MPEG-TS. Alla ljud och
 * undertexter som ryms i formatet kommer med: MP4 tar inga undertexter. Börjar vid
 * första nyckelbilden efter det som visas, och fortsätter under en paus. Med "timeshift"
 * på börjar den i stället strax före det som visas (men först när strömmen har kommit i gång), och läser ur minnet på egen hand:
 * paus, hur lång som helst, och spolning märks inte i filen. En fil som har något i sig
 * skrivs aldrig över. NULL slutar, och kommer tillbaka när filen är klar eller efter en
 * sekund: har disken mycket att göra tar det längre, och state blir 3 när allt ligger
 * säkert på den. dope_open, dope_stop och dope_free slutar också, men i en film blir det
 * klart när filmen är läst. När en inspelning är klar, och hur det gick, står också i
 * dope_event så länge något är öppet. En i taget. 0 om det gick, annars -1: se
 * dope_record_error. */
int32_t dope_record(dope_player *player, const char *path);
/* Som dope_record, men från en tid bakåt, i samma sekunder som dope_get_window. Börjar
 * upp till omkring tre sekunder före from. Kräver "timeshift" och MPEG-TS, annars börjar den
 * som dope_record. Det som inte längre finns i minnet är inte med. */
int32_t dope_record_from(dope_player *player, const char *path, double from);
/* Spelar in eller laddar ned address med en egen förbindelse och samma
 * inställningar från dope_set, utan att något behöver spelas. En fil på disken går
 * också bra: så blir en färdig inspelning i TS till MP4 eller MKV. Tål kontot bara en
 * förbindelse får inget annat spelas från det samtidigt. dope_open och dope_stop
 * rör den inte. Bryts förbindelsen försöker den igen tills dope_record med NULL. */
int32_t dope_record_open(dope_player *player, const char *address, const char *path);

/* Inspelning, omformning och utläsning som också kan gå till programmet i stället för
 * till en fil, och komma från det. Hur det ska bli väljs före med dope_set:
 *
 *   "record-format"         "ts", "mp4", "mkv", "hls", "wav" eller "vtt". Tomt: filens
 *                           namn avgör (.m3u8 är HLS), och till write blir det TS
 *   "record-audio"          "copy" rör inget (vanligt), "fit" gör om det som inte ryms i
 *                           formatet till AAC i stereo (vanligt i HLS), "aac" gör om allt som
 *                           inte redan är AAC i mono eller stereo, "ac3" allt som inte redan
 *                           är AC-3, och "eac3" allt som inte är AC-3 eller E-AC-3. De två
 *                           blir 5.1 när ljudet har fler än två kanaler, annars stereo
 *   "record-audio-track"    bara de här ljuden, som "2" eller "0,2": numret är audio_number i
 *                           dope_look, räknat från 0 bland alla ljud, också de tysta. Tomt är alla.
 *                           Gäller före språken. Ligger ljuden för sig i HLS eller DASH hämtas
 *                           bara det första av dem. Ett nummer som inte finns sägs när det är klart
 *   "record-audio-bitrate"  i bitar per sekund för ljud som görs om, 32000 till 1024000. Annars
 *                           192000, och i 5.1 448000 i AC-3 och 384000 i E-AC-3. AC-3 tar det
 *                           närmaste som finns, högst 640000, och AAC högst 512000
 *   "record-segment"        så långa bitar i HLS, i sekunder, annars 6. De börjar på en
 *                           nyckelbild om det går, och kan därför bli längre
 *   "record-segment-most"   längre än så blir ingen bit i HLS, inte heller den första, 0,5 till
 *                           60 sekunder. En bit klipps då mellan nyckelbilderna när det
 *                           behövs, och går bara att spela efter den före. EXT-X-TARGETDURATION
 *                           blir talet, avrundat. Är det lite längre än "record-segment" är det
 *                           oftare en nyckelbild först. Den sista biten kan få med en
 *                           tiondels sekund till av ljudet. 0 (vanligt) är som ovan
 *   "record-window"         så många bitar står kvar i listan i en sändning, minst 3. Äldre
 *                           filer tas bort. 0 (vanligt) är som för en film: allt står kvar
 *   "record-text"           vilken undertext som ska till "vtt", räknat från 0
 *
 * Bilden kan göras om till H.264, i 8 bitar, hela bilder och vanliga färger (SDR):
 *
 *   "record-video"          "copy" rör inget (vanligt), "h264" gör alltid om, "fit" gör om det
 *                           som inte ryms i formatet eller inte är vanlig H.264, och det som
 *                           är större eller tätare än nedan. Tomt är "fit" om något av
 *                           height, rate och burn-text är valt, annars "copy"
 *   "record-video-bitrate"  bitar per sekund i medel, från 100000. Tomt: efter storlek och
 *                           takt, 6 Mbit/s i 1080p25 och 8,5 i 1080p50. Som mest en
 *                           fjärdedel mer
 *   "record-video-height"   högst så hög, från 64 till 2304, och så bred som ryms i 16:9.
 *                           Blir aldrig större än den är
 *   "record-video-rate"     högst så många bilder i sekunden. Är de fler tas var annan bort,
 *                           eller fler, så 50 blir 25 när det står 30
 *   "record-video-threads"  så många trådar får avkodaren och kodaren var, 1 till 64. Tomt:
 *                           tre fjärdedelar av datorns, högst 8. De går efter allt annat
 *                           som programmet gör (inte i Windows)
 *   "record-video-hwdec"    "auto" avkodar filmen på grafikkortet när det går, "yes" också när
 *                           drivrutinen räknar på processorn, "no" är det vanliga. Bara
 *                           avkodningen: bilden kodas alltid i programvara. Programvaran tar
 *                           över när kortet inte klarar något, och dope_event säger vem det
 *                           blev. Påverkas inte av "hwdec"
 *   "record-burn-text"      undertexten som ska synas i bilden, räknad från 0 bland alla
 *                           DOPE_TEXT från dope_look, också de som är bilder (DVB, PGS, VobSub).
 *                           Den ligger då inte i filen för sig
 *   "record-live"           "yes" hoppar hellre över bilder än kommer efter, och har kortast
 *                           fördröjning. "no" tar den tid det tar. Tomt: "yes" för en sändning
 *                           från nätet och för det som spelas, annars "no"
 *
 * dope_event säger vad bilden blir, och när bilder hoppas över för att datorn inte hinner.
 * dropped i dope_get_recording räknar dem.
 *
 * De gäller också dope_record, dope_record_from och dope_record_open.
 *
 * HLS blir flera filer bredvid path: listor, bitar i fMP4 och undertexter i WebVTT. WAV är
 * ett ljud i 16 kHz mono med 16 bitar. VTT är en undertext som är text, inte bilder. */

/* Tar emot det som är klart, i ordning och från bibliotekets egen tråd. name är NULL när
 * det är en enda ström (TS, MP4 i bitar, MKV, WAV, VTT). I HLS är det filens namn, med
 * hela innehållet på en gång: samma namn igen ersätter, och data NULL betyder att filen ska
 * bort. "master.m3u8" är huvudlistan, och kommer när det går att börja spela. data gäller
 * bara under anropet. Svara 0, eller något annat för att sluta. Tar det tid får en egen
 * källa vänta, men det som spelas väntar aldrig: då fattas en bit. */
typedef int32_t (*dope_write)(void *user, const char *name, const uint8_t *data, size_t size);
/* Lämnar högst size bytes av en ström i data, och svarar hur många. Får vänta. 0 är slutet
 * och under noll ett fel. Anropas från en egen tråd, en gång i taget. */
typedef int64_t (*dope_read)(void *user, uint8_t *data, size_t size);

/* Fyll med nollor först. Kan växa i slutet. */
typedef struct dope_job {
    /* Filer eller adresser som läses den ena efter den andra, till en enda film med
     * tider som fortsätter. Med count 0 och utan read tas det som spelas. */
    const char *const *addresses;
    int32_t count;
    double start;       /* så många sekunder in i den första börjar det, vid nyckelbilden före.
                         * För det som spelas: från en tid som i dope_record_from */
    dope_read read;     /* eller läs från programmet */
    const char *path;   /* en ny fil */
    dope_write write;   /* eller lämna till programmet: en av dem */
    void *user;         /* till read och write */
} dope_job;
/* Som dope_record_open, och slutar med dope_record NULL. size är sizeof(dope_job). Allt
 * kopieras utom user. read och write får inte anropa något här med samma spelare, och kan
 * anropas tills dope_get_recording ger state 3 eller 4. dope_free väntar på att de svarar,
 * så read måste ge något eller 0 när programmet vill sluta. */
int32_t dope_record_job(dope_player *player, const dope_job *job, size_t size);

/* Vad en fil eller ström innehåller. */
typedef struct dope_contents {
    double seconds;     /* 0 när längden inte är känd, som i en sändning */
    int32_t count;      /* så många spår finns, även om alla inte fick plats */
    int32_t reserved;
    char container[20]; /* som i dope_info */
    char error[236];    /* varför det inte gick, utan adress */
    int32_t reason;     /* ett DOPE_REASON när det inte gick, annars 0 */
    int32_t reserved2;
} dope_contents;
typedef struct dope_content {
    int32_t kind;       /* 0 bild, annars DOPE_AUDIO eller DOPE_TEXT */
    int32_t is_default, forced, hearing_impaired, described;
    int32_t width, height, aspect_w, aspect_h;
    int32_t turn;       /* så många grader medurs ska bilden vridas */
    int32_t hdr;        /* 0 nej, 1 PQ, 2 HLG */
    int32_t sample_rate, channels;
    int32_t text_number; /* till "record-text", eller -1 när det inte är text */
    double rate;        /* bilder i sekunden */
    char codec[20];     /* som i dope_track och dope_media */
    char format[40];    /* som i CODECS i HLS, till exempel "avc1.64001f", eller tomt */
    char language[20];
    char name[128];
    int32_t layer;      /* 1 eller 2 när codec är "MPEG", 3 när den är "MP3", annars 0: inte känt eller annat */
    int32_t audio_number; /* till "record-audio-track", eller -1 när det inte är ljud */
    int32_t atmos;      /* 1 när ljudet har Atmos */
    int32_t reserved;
} dope_content;
/* Ser efter vad address innehåller, utan att spela och utan att störa det som spelas:
 * bara inställningarna från dope_set används. Läser början, och slutet av en fil i TS. Ger
 * högst count spår. size är sizeof(dope_contents) och each är sizeof(dope_content). Väntar
 * på nätet, så gör det i en egen tråd. 0 om det gick, annars -1. Noll är okänt. */
int32_t dope_look(dope_player *player, const char *address, dope_contents *contents, size_t size,
                  dope_content *tracks, size_t each, int32_t count);
/* Bilden så många sekunder in i address, som en PNG som är högst width punkter bred (0: som
 * den är). Den görs i samma form och färger som dope_still, och lämnas tillbaka med
 * dope_still_free. I en sändning blir det den första som kommer. Väntar, som dope_look. */
uint8_t *dope_picture(dope_player *player, const char *address, double seconds, int32_t width, size_t *size);

/* Så många bytes är skrivna, eller -1 när inget spelas in. */
int64_t dope_recorded(dope_player *player);

/* Hur inspelningen går, eller hur den senaste gick. Kan växa i slutet. */
typedef struct dope_recording {
    /* 0 ingen, 1 väntar på förbindelsen eller en nyckelbild, 2 spelar in, 3 klar,
     * 4 tog slut på grund av ett fel. Det som hann skrivas är kvar och spelbart. Slutar en MP4
     * eller MKV minst två sekunder före det som filen själv säger är det också ett fel, med
     * DOPE_REASON_MISSING. En MKV utan längd och en MP4 i bitar säger det inte alltid, och TS aldrig. */
    int32_t state;
    int32_t omitted;    /* spår som inte går att spara, namnen i dope_record_error */
    double seconds;     /* så lång är inspelningen */
    int64_t bytes;
    int64_t reconnects; /* gånger förbindelsen bröts och en ny öppnades */
    int64_t joined;     /* gånger tiden fogades ihop: något saknades eller hoppade */
    int64_t skipped;    /* bilder som inte är med, för att de byggde på något som saknades */
    int64_t dropped;    /* paket som inte är med, för att disken inte hann */
    double started;     /* så många sekunder in i källan den verkligen börjar: på en
                         * nyckelbild. Under 0 när det inte går att veta, som i en sändning */
    int64_t missing;    /* bitar i en HLS-film som inte fanns på servern och hoppades över */
    int32_t reason;     /* ett DOPE_REASON till det som dope_record_error säger, annars 0 */
    int32_t reserved;
} dope_recording;
/* size är sizeof(dope_recording). */
void dope_get_recording(dope_player *player, dope_recording *recording, size_t size);
/* Varför inspelningen inte gick, varför den väntar just nu, eller vad som inte är med fast
 * den gick. Aldrig någon adress. Som dope_error, och orsaken finns i dope_recording. */
size_t dope_record_error(dope_player *player, char *text, size_t size);

/* Vad låten heter, så som filen eller radiostationen säger det, från det att den hörs.
 * name är "title", "artist", "album", "album-artist", "composer", "genre", "date",
 * "track" (som "3/12"), "disc", "comment", "lyrics" eller "station". "cover" ger
 * omslagets sort, som "image/jpeg". Skriver som dope_error, och är tom när det inte
 * är känt. Billig att fråga ofta. */
size_t dope_tag(dope_player *player, const char *name, char *text, size_t size);
/* Omslaget så som det låg i filen, eller NULL. Lämnas tillbaka med dope_still_free. */
uint8_t *dope_cover(dope_player *player, size_t *size);

/* Det som ska spelas när det här är slut. NULL tar bort det, och en ny ersätter den
 * förra. Musik fortsätter på provet när, utan glapp, om båda har samma antal kanaler
 * och samma takt. Allt annat byts som med dope_open när det är slut, och då måste
 * dope_wait_frame anropas. Går nästa inte att spela säger dope_error varför, när det
 * är dess tur. Glöms vid dope_open. 0 om det gick, annars -1. */
int32_t dope_next(dope_player *player, const char *address);
/* Så många gånger har det gått vidare till nästa sedan dope_open. Ökar när den nya
 * börjar höras. Samtidigt byter dope_tag och dope_get_state till den, och dope_event
 * säger "nästa börjar". Säg då vad som kommer efter den. */
int64_t dope_passed(dope_player *player);

/* Underlag för att rita musiken, så som den hörs just nu: efter equalizer och nattläge
 * men före volymen. bands får band_count tal i decibel, från -100 till 0 där 0 är en ton
 * på fullt, i lika breda steg för örat från 30 till 16000 Hz. wave får de senaste
 * wave_count proven, vänster och höger om vartannat. Var och en får vara NULL. Ger
 * ljudets takt i Hz, eller 0 när inget finns än och när ljudet går orört. Ljudet börjar sparas vid första
 * frågan och slutar två sekunder efter den sista. Fråga gärna för varje bild. */
int32_t dope_scope(dope_player *player, float *bands, int32_t band_count, float *wave, int32_t wave_count);

/* Från 0 till 2, där 1 är som inspelat. Över det förstärks ljudet, och topparna
 * hålls mjukt nere så att de inte klipps. */
void dope_volume(dope_player *player, double volume);

#define DOPE_AUDIO 1
#define DOPE_TEXT 2
#define DOPE_SECOND_TEXT 3 /* bara i dope_choose */
#define DOPE_AUTO -1
#define DOPE_OFF -2

/* Ett ljud eller en undertext som går att välja. */
typedef struct dope_track {
    int64_t id;
    int32_t kind; /* DOPE_AUDIO eller DOPE_TEXT */
    int32_t selected, is_default, forced, hearing_impaired;
    int32_t described; /* syntolkat ljud */
    int32_t second; /* visas som den andra undertexten */
    char codec[20]; /* ljud från MPEG heter "MP3" i lager 3, och "MPEG" i andra eller tills det syns */
    char language[20];
    char name[128];
} dope_track;

/* Skriver högst count spår och ger hur många som finns. De kan bli fler när
 * mer av strömmen är läst, och ändras mitt i en sändning. Dold textning i bilden
 * (amerikansk tv) är också undertexter, med codec "CEA-608" eller "CEA-708" och namn
 * som "CC1" och "Service 1" när sändningen inte ger något. Berättar den inte vilka som
 * finns dyker de upp när den första texten kommer. */
int32_t dope_tracks(dope_player *player, dope_track *tracks, int32_t count);
/* 1 när ljudet med det id:t från dope_tracks har Atmos, annars 0. För ljud som ligger i samma
 * ström eller fil syns det när det första av det är läst, och i HLS och DASH när listan säger det. */
int32_t dope_track_atmos(dope_player *player, int64_t id);
/* Byter spår utan avbrott. id är från dope_tracks, eller DOPE_AUTO, eller
 * DOPE_OFF för undertexter. Gäller tills nästa dope_open. 0 om det gick.
 * DOPE_SECOND_TEXT visar en undertext till, upptill, tills DOPE_OFF. Den kan inte
 * vara samma som den första, och i HLS och DASH går inte två som båda hör till
 * strömmen. */
int32_t dope_choose(dope_player *player, int32_t kind, int64_t id);
/* Lägger till en egen undertext (SRT, WebVTT, TTML, ASS eller SSA) från en fil, http://
 * eller https:// till det som är öppnat, tills nästa dope_open. Noll i filen är
 * filmens början. Ger ett id för dope_choose, som går att välja genast, eller -1.
 * Den läses i bakgrunden. Går det inte försvinner den ur dope_tracks, och varför
 * står i dope_error. En adress ger en förbindelse till medan den hämtas, som ett
 * konto med bara en kan neka. "header:Namn" skickas bara till samma dator som
 * filmen. language och name får vara NULL. Språket behövs också för att läsa
 * filer som inte är i UTF-8. SRT, WebVTT, TTML, ASS, SSA och MicroDVD (.sub med text), som
 * räknar i bilder och följer filmens bildfrekvens om filen inte säger sin egen. */
int64_t dope_add_text(dope_player *player, const char *address, const char *language, const char *name);

/* 1 när en ny bild ska visas nu, annars 0. wait_ms blir hur länge det går att
 * vänta innan nästa anrop. */
int32_t dope_next_frame(dope_player *player, dope_frame *frame, int32_t *wait_ms);
/* Väntar tills en ny bild eller undertext ska visas, eller dope_overlay ändrar något, men högst timeout_ms. 1 om det kom en,
 * annars 0. Passar en egen tråd som säger till fönstret att rita om sig. De
 * andra funktionerna går att anropa under tiden. Använd antingen den här
 * eller dope_next_frame, för båda tar nästa bild. */
int32_t dope_wait_frame(dope_player *player, int32_t timeout_ms);

/* Lägger en egen bild ovanpå videon och undertexterna, till exempel en knapp,
 * från nästa dope_gl_draw eller dope_metal_draw. id är programmets eget nummer: samma nummer byter
 * ut den förra, och lägst nummer ligger underst. x och y räknas från ytans
 * övre vänstra hörn och får ligga utanför, och allt är i ytans bildpunkter.
 * bgra är blått, grönt, rött och täckning i en byte var, med färgerna redan
 * multiplicerade med täckningen, och stride är bytes mellan raderna. Allt
 * kopieras under anropet. NULL tar bort bilden. Går att anropa från vilken tråd
 * som helst, väcker dope_wait_frame, och gäller genom dope_open och dope_stop
 * och när inget spelas. Högst 16384 gånger 16384, och 8192 på Apple TV HD. Syns inte i dope_still.
 * 0 när det gick, annars -1. */
int32_t dope_overlay(dope_player *player, int32_t id, int32_t x, int32_t y, int32_t width, int32_t height,
                     int32_t stride, const uint8_t *bgra);

void dope_get_state(dope_player *player, dope_state *state);
void dope_get_media(dope_player *player, dope_media *media);
/* size är sizeof(dope_info). */
void dope_get_info(dope_player *player, dope_info *info, size_t size);

/* Hur nära gränsen avkodningen ligger, i medel över de senaste fyra sekunderna film. Räknas
 * alltid, och kostar ingenting att fråga om: gör det gärna varannan sekund, från samma tråd som
 * dope_get_state. Kan växa i slutet, så ge alltid storleken. */
#define DOPE_STRAIN_NONE 0
/* Inget hoppas över än, men en tyngre scen kan bli för mycket: load är minst 0,7, eller så har
 * de färdiga bilderna nästan tagit slut flera gånger de senaste 10 s, eller några blivit grövre. */
#define DOPE_STRAIN_NEAR 1
#define DOPE_STRAIN_SKIPPING 2 /* bilder har hoppats över de senaste 10 s */
typedef struct dope_load {
    /* Den del av processorn som avkodningen behöver för att hinna med bildtakten, av de kärnor
     * den kan använda. Vid 1 går det precis inte. 0 är okänt, som den första sekunden film.
     * Farten i dope_set räknas in. Det som andra program tar syns inte här, men i strain. */
    double load;
    double picture_ms;  /* processortid för en bild, i alla trådar tillsammans */
    double interval_ms; /* tiden mellan två bilder, så som de spelas */
    /* Bilder som inte syntes för att avkodningen inte hann, sedan dope_open, och de senaste 10 s.
     * dropped i dope_state räknar också det som den som ritar inte hann. */
    uint64_t skipped;
    int32_t skipped_lately;
    int32_t strain;     /* ett DOPE_STRAIN: det som programmet kan gå efter */
    int32_t cores;      /* så många kärnor kan avkodaren använda */
    int32_t on_card;    /* 1 när grafikkortet avkodar. Då gäller talen bara det som är kvar */
    /* Bilder, eller fält, som visades lite grövre för att avkodningen skulle hinna, på samma
     * sätt som skipped och skipped_lately. Bara H.264 och HEVC i programvara. */
    uint64_t coarse;
    int32_t coarse_lately;
    int32_t reserved;
} dope_load;
/* size är sizeof(dope_load). Allt är noll när inget spelas. */
void dope_get_load(dope_player *player, dope_load *load, size_t size);

/* Provar i bakgrunden om grafikkortet klarar det som spelas just nu, utan att något byts: ett
 * par sekunder av strömmen avkodas en gång till på kortet, och varje bild jämförs punkt för
 * punkt med programvarans. "hwdec" ändras aldrig härifrån. Ingen ny förbindelse öppnas.
 *
 * Anropas när en bild spelas, från vilken tråd som helst, och väntar aldrig på kortet. Fråga
 * sedan dope_get_try då och då, till exempel varannan sekund. Svaret brukar ta 3 till 15 s: provet
 * väntar på en bild att börja från. Det görs med låg prioritet, och bara när kortet då ser
 * långsamt ut mäts ett trettiotal bilder till med vanlig. Det avbryts när en bild kommer för
 * sent. dope_open, dope_stop och dope_free avbryter det också, och de två sista
 * väntar då högst en kvarts sekund på det.
 *
 * 0 när provet har börjat eller redan pågår, annars -1, och då står svaret i dope_get_try.
 *
 * En drivrutin som hänger låser varken spelaren eller programmet, men en som kraschar tar med
 * sig hela programmet. Skriv därför på disken att ett prov pågår före anropet, och ta bort det
 * när svaret har kommit. Finns det kvar vid nästa start ska programmet inte prova igen. */
int32_t dope_try_card(dope_player *player);

#define DOPE_TRY_NONE 0        /* inget prov av det som spelas nu */
#define DOPE_TRY_WORKING 1
#define DOPE_TRY_GOOD 2        /* klarar det: varje bild var exakt lika, och tog högst 60 % av bildtakten */
#define DOPE_TRY_SLOW 3        /* rätt, men för långsamt. Kan bero på annat som körs: prova igen en annan dag */
#define DOPE_TRY_WRONG 4       /* bilden blev inte som i programvaran */
#define DOPE_TRY_UNSUPPORTED 5 /* kortet avkodar inte formatet, eller inte i den storleken */
#define DOPE_TRY_NO_CARD 6     /* inget kort som går att använda */
#define DOPE_TRY_NOT_NOW 7     /* blev inte av eller avbröts. Säger inget om kortet: försök senare */
#define DOPE_TRY_NO_ANSWER 8   /* drivrutinen svarar inte. Prova inte igen förrän programmet startats om */
/* Kan växa i slutet, så ge alltid storleken. */
typedef struct dope_try {
    int32_t state;      /* ett DOPE_TRY. 0 igen efter dope_open och dope_stop */
    int32_t compared;   /* så många bilder jämfördes */
    /* Så lång tid gick det mellan bilderna från kortet när de också hämtades till datorns minne.
     * När kortet klarar det är det en övre gräns: det kan gå fortare när det spelas på riktigt. */
    double card_ms;
    double software_ms; /* processortid för en bild i programvara, som picture_ms i dope_load */
    double interval_ms; /* tiden mellan två bilder i vanlig fart. Tiderna är 0 när de är okända */
    /* Kortet och drivrutinen med version, för att minnas svaret tills någon av dem byts. Tomma när
     * provet inte kom så långt. */
    char card[128];
    char driver[128];
    char why[256];      /* varför, i klartext och utan adress. Tom när kortet klarar det */
} dope_try;
/* size är sizeof(dope_try). */
void dope_get_try(dope_player *player, dope_try *out, size_t size);

/* Det senaste felet, eller varför det står still just nu. Skriver högst size
 * bytes, med avslutande nolla, och ger textens hela längd. 0 är inget fel. */
size_t dope_error(dope_player *player, char *text, size_t size);

/* Vad felet i dope_error beror på, så att programmet kan välja vad det ska säga.
 * Det kommer ur serverns svar och är ibland en gissning. 0 är inget fel. Fler
 * tal kan komma, så behandla okända som DOPE_REASON_OTHER. */
#define DOPE_REASON_FULL 1        /* kontot används redan på så många ställen som det får */
#define DOPE_REASON_LOGIN 2       /* kontot är fel eller har gått ut */
#define DOPE_REASON_BLOCKED 3     /* tjänsten nekar den här kanalen, eller släpper inte in oss */
#define DOPE_REASON_MISSING 4     /* kanalen finns inte eller sänder inte */
#define DOPE_REASON_DOWN 5        /* servern är trasig eller tar inte emot */
#define DOPE_REASON_FORMAT 6      /* det som kom går inte att spela. Ljudet kan spelas ändå: se failed i dope_media */
#define DOPE_REASON_SILENT 7      /* servern svarar, men inget kommer */
#define DOPE_REASON_UNREACHABLE 8 /* fel namn, eller inget nät */
#define DOPE_REASON_INSECURE 9    /* certifikatet går inte att lita på */
/* De här gäller bara det som sparas: */
#define DOPE_REASON_CONTAINER 10  /* spåret går inte att lägga i det valda formatet */
#define DOPE_REASON_DISK_FULL 11
#define DOPE_REASON_DISK 12       /* går inte att skriva: ingen mapp, ingen rätt, eller filen finns */
/* Också det som spelas: */
#define DOPE_REASON_KEY 13        /* nyckeln till det som är krypterat saknas eller passar inte */
#define DOPE_REASON_DENIED 14     /* en lista leder till ett protokoll som "follow-schemes" inte tillåter */
#define DOPE_REASON_FILE 15       /* filen finns inte eller får inte läsas */
#define DOPE_REASON_OTHER 100
int32_t dope_reason(dope_player *player);

/* Vems felet är när bilden står still, också mitt i en kanal som nyss gick. 0 så länge
 * den rör sig, även när förbindelsen är borta men förrådet räcker, och i paus.
 * Korta stopp går över av sig själva, så vänta gärna någon sekund innan det visas.
 * Okända tal betyder att det inte går att veta. */
#define DOPE_FAULT_CONNECTION 1 /* tittarens uppkoppling: inget nät, eller namnet går inte att slå upp */
#define DOPE_FAULT_SERVER 2     /* servern svarar med fel, stänger eller tar inte emot */
#define DOPE_FAULT_STREAM 3     /* data kommer i tid men är trasig, eller så sänds kanalen inte */
#define DOPE_FAULT_SLOW 4       /* för långsamt eller tyst. Det går inte att veta om det är 1 eller 2 */
#define DOPE_FAULT_ACCOUNT 5    /* kontot är upptaget, fel eller nekat. Se dope_reason */
int32_t dope_fault(dope_player *player);

/* Det spelaren har lärt sig om kanalen, som en kort text att spara och ge till
 * dope_set "memory" nästa gång. Hämta den före dope_open och dope_stop. Aldrig
 * någon adress i den. Skriver som dope_error, och 0 är inget att spara. */
size_t dope_get_memory(dope_player *player, char *text, size_t size);

/* Länken (skd://...) i en ström som är låst med FairPlay, den senaste som strömmen har sagt.
 * Spelaren låser inte upp FairPlay: det gör Apples egen spelare, som ska få strömmens adress.
 * Finns så snart listan är läst, också efter att spelaren har gett upp, tills nästa dope_open
 * eller dope_stop. Skriver som dope_error, och 0 är att det inte finns någon. Den kan vara
 * hemlig, och skrivs därför aldrig i fel eller händelser. */
size_t dope_fairplay_link(dope_player *player, char *text, size_t size);

/* Loggen över hur kanalen mår: stopp, avbrott, ojämnt nät, nekade svar,
 * byte av kvalitet och vad spelaren gjorde åt det, och spår i format vi inte
 * kan ("kan inte spela bilden: format 0xd2 (AVS2)") eller att strömmen har
 * bara ljud. Ger nästa händelse efter
 * nummer after, med sekunder efter öppningen, och dess nummer. 0 när det inte
 * finns någon. Börja med 0. Också det som händer i en omvandling, även när inget
 * spelas: då räknas sekunderna från att den började. Aldrig någon hel adress i texten. De senaste 200
 * sparas, till dope_stop. */
uint64_t dope_event(dope_player *player, uint64_t after, char *text, size_t size);

/* Ritning med OpenGL 3.0 eller OpenGL ES 3.0, eller senare. Alla anropas
 * i tråden där samma sammanhang är aktivt. */
typedef struct dope_gl dope_gl;
/* Ger adressen till en funktion i OpenGL, till exempel eglGetProcAddress. */
typedef void *(*dope_get_proc)(void *user, const char *name);

/* NULL om det inte går. Varför skrivs i error, om den inte är NULL. */
dope_gl *dope_gl_new(dope_get_proc get_proc, void *user, char *error, size_t size);
/* Ritar spelarens senaste bild i rätt form med undertexter, och svart runt om. turned är 1 när
 * första raden ska överst i ett fönster, som i Qt. Efteråt är inget program
 * och ingen textur vald, och blandning, djup och sax är avslagna. */
void dope_gl_draw(dope_gl *gl, dope_player *player, uint32_t framebuffer, int32_t width, int32_t height,
                  int32_t turned);
/* Skärmen har just bytt till det som dope_gl_draw eller dope_metal_draw ritade: anropas direkt efter att
 * bufferten har bytts, som när QOpenGLWidget säger frameSwapped, eller i CADisplayLink. Behövs bara för
 * "display-rate", och bara när bytet väntar på skärmen. Gör det inte det, eller stämmer
 * inte frekvensen, visas bilderna efter sin egen tid som vanligt. Vilken tråd som helst. */
void dope_swapped(dope_player *player);
/* 1 när ytan som ritas på tar emot HDR: PQ i BT.2020, med minst tio bitar per
 * färg. Då blir allt som ritas PQ, även vanlig bild och undertexter. Avstängt
 * från början, och då räknas HDR om till en vanlig skärm. Gäller från nästa
 * dope_gl_draw. Den som slår på det ska själv ha ställt in fönstret för PQ. */
void dope_gl_hdr(dope_gl *gl, int32_t on);
/* Ska göras medan sammanhanget finns kvar. NULL går bra. */
void dope_gl_free(dope_gl *gl);

/* Kopieringsskyddat med Widevine på Android. Systemet har nycklarna, låser upp och avkodar, och
 * ritar bilden rakt i ett fönster. Den kommer aldrig hit som punkter. dopeplayer hämtar licensen
 * ("widevine" i dope_set) på strömmens enda förbindelse, håller takten och spelar ljudet. Bara
 * låsta strömmar rör Widevine. Går det inte står orsaken i dope_error, och då spelas inte heller
 * ljudet ensamt.
 *
 * Fönstret: med dope_show_android behövs inget mer, för den lånar ut sitt fönster så länge det
 * behövs. Annars ska appen lämna ett eget här: window är ANativeWindow från en SurfaceView
 * (ANativeWindow_fromSurface), inte en TextureView, som ofta blir svart, och inget annat får rita i
 * det (varken OpenGL eller lockCanvas). Det gäller tills det byts. NULL tar tillbaka det, och ska
 * göras i surfaceDestroyed. Efter 1 används det förra inte mer. 0 om systemet inte släppte det på
 * fem sekunder. Får sättas när som helst, och betyder inget för det som inte är låst. Saknas fönstret
 * säger dope_error det efter en och en halv sekund. Efter ett byte kommer bilden vid nästa nyckelbild.
 *
 * Det här går inte medan det spelas, och nekas:
 * - Bildinställningar ("brightness" till "rotate" i dope_set): -1. De som redan är satta gör inget.
 *   Appen ger fönstret rätt form själv, med aspect_w och aspect_h i dope_get_media.
 * - dope_still ger NULL. dope_next_frame eller dope_wait_frame ska anropas som vanligt, för det är då
 *   bilden visas i fönstret, men dope_next_frame ger aldrig någon bild och dope_gl_draw har inget att
 *   rita. dope_show_android sköter det själv. Skyltar och undertexter ritas inte: lägg appens egna i en vy ovanpå.
 * - Inspelning, också en som redan pågår: "bilden är kopieringsskyddad: den går bara att visa".
 *   dope_record_open och dope_look låser aldrig upp Widevine.
 * - "timeshift-folder": det sparas bara i minnet, låst som det kom, och dope_event säger det.
 * dope_show_black och dope_show_pause tar tillbaka fönstret, och bilden kommer igen vid nästa nyckelbild.
 *
 * På andra system görs inget med fönstret, och det sägs att Widevine inte stöds. */
int32_t dope_protected_window(dope_player *player, void *window);

/* Visar bilden på en egen tråd i spelaren, så att programmet aldrig står i vägen: den väntar på
 * nästa bild, ritar och byter buffert själv. För ett program i till exempel Python, där en egen
 * ritslinga väntar på språkets lås. Medan en dope_show har spelaren får ingen anropa
 * dope_wait_frame, dope_next_frame, dope_gl_draw eller dope_swapped för den. Alla anrop får komma
 * från vilken tråd som helst. Den som håller sammanhangets eget lås (CGLLockContext) får inte
 * anropa dope_show_player, dope_show_pause eller dope_show_free, som väntar på ritningen. */
typedef struct dope_show dope_show;
/* Linux och Windows: spelaren gör ett eget sammanhang för OpenGL på programmets fönster, som inget
 * annat får rita i. Den ger NULL om det inte går, och varför skrivs i error, om den inte är NULL.
 * window är ett fönster i X11. display är namnet på skärmen, eller NULL för den vanliga: spelaren
 * har en egen förbindelse dit. surface är en wl_surface hos display, en wl_display som lever längre
 * än dope_show, eller NULL när spelaren själv ska ta reda på den (kräver Wayland 1.23). hwnd är ett HWND, och anropet ska göras i fönstrets egen tråd. */
#ifdef __ANDROID__
/* Android. window är ett ANativeWindow, som ANativeWindow_fromSurface ger. Appen håller det vid liv tills
 * dope_show_window har bytt bort det eller dope_show_free är klar, och släpper det med 0 i surfaceDestroyed.
 * Inget annat får rita i det. Resten som för Linux. */
dope_show *dope_show_android(void *window, char *error, size_t size);
#elif defined(__linux__)
dope_show *dope_show_x11(const char *display, uint64_t window, char *error, size_t size);
dope_show *dope_show_wayland(void *display, void *surface, char *error, size_t size);
#endif
#ifdef _WIN32
dope_show *dope_show_windows(void *hwnd, char *error, size_t size);
#endif
#ifdef __APPLE__
/* macOS. context är ett NSOpenGLContext som programmet har gjort och satt på sin vy. Programmet
 * sköter setView och update, i fönstrets tråd och med CGLLockContext och dope_show_lock tagna i
 * den ordningen. Bytet väntar inte på skärmen. NULL om det inte går. Varför skrivs i error, om
 * den inte är NULL. */
dope_show *dope_show_mac(const void *context, char *error, size_t size);
/* macOS, med Metal i stället för OpenGL: bilden lämnas i förväg med sin tid, och shown i
 * dope_show_numbers räknar när den syntes. layer är ett CAMetalLayer som programmet har i sin vy,
 * och som inget annat ritar i. NULL direkt om det inte går, som utan kort med Metal. Varför skrivs
 * i error, och då går det att ta dope_show_mac i stället. Går det sönder senare blir running 0:
 * släpp den då och börja om med den ena eller den andra.
 *
 * I huvudtråden: den här, dope_show_free, och dope_show_window med ett nytt lager.
 * I vilken tråd som helst: allt annat.
 * - Spelaren ställer in lagrets kort, format, färgrymd, antal ytor och drawableSize. Programmet
 *   rör inget av det, och inte heller presentsWithTransaction. Plats och contentsScale är vyns.
 * - Ny storlek, helskärm eller en skärm med annan skala: dope_show_size med bredd och höjd i
 *   skärmens punkter, när vyn har ändrats. framebuffer och turned används inte. Tills nästa bild
 *   är ritad sträcks den förra ut av systemet.
 * - Flyttas vyn med sitt lager till ett annat fönster eller en annan skärm behövs inget mer.
 * - Får vyn ett nytt lager: dope_show_window(show, (uint64_t)lagret, ...). Före det släpps det
 *   gamla med 0, eller så byts det direkt. 0 också om det inte är ett CAMetalLayer.
 * - Är fönstret dolt eller sover skärmen står bilden still, och filmen går vidare. Anropa
 *   dope_show_redraw när fönstret syns igen, annars kan det ta en sekund till.
 * - dope_show_lock behövs inte: tråden rör aldrig vyn eller fönstret. Att hålla låset gör inget.
 *   Efter dope_show_pause kan en bild som redan är lämnad synas några hundradelar till.
 * - Ett dolt fönster får aldrig dope_show_free, dope_show_player eller dope_show_pause att vänta. Men
 *   spelaren kan hålla kvar det gamla lagret upp till en sekund till, utan att röra det. */
dope_show *dope_show_metal(const void *layer, char *error, size_t size);
#endif
/* Spelaren som ska visas, eller NULL för svart. Den förra används inte mer efter anropet, och får
 * då släppas. En spelare hör till högst en dope_show. */
void dope_show_player(dope_show *show, dope_player *player);
/* Byter fönster medan filmen går: ett nummer i X11, en wl_surface eller ett HWND. 0 släpper det
 * som är, och ska göras innan ett fönster (i Wayland dess yta) försvinner eller görs om. Efter 1
 * används det förra inte mer. Efter 0 hann tråden inte släppa det på timeout_ms, men gör det så
 * fort den kan. Anropas i Windows i fönstrets egen tråd. Behövs inte på en Mac, utom för ett nytt
 * lager med dope_show_metal. */
int32_t dope_show_window(dope_show *show, uint64_t window, int32_t timeout_ms);
/* Storleken i skärmens punkter, och framebuffer och turned som i dope_gl_draw. Inget ritas
 * före det första anropet. Väntar aldrig på ritningen, som ritar om när något ändrades. */
void dope_show_size(dope_show *show, uint32_t framebuffer, int32_t width, int32_t height, int32_t turned);
/* Ritar om, som efter update eller dope_set. Väntar aldrig på ritningen. */
void dope_show_redraw(dope_show *show);
/* 1 när skärmen som fönstret är på kan visa HDR. Filmer i HDR går då dit som HDR, och allt annat visas
 * som vanligt: spelaren byter själv mellan filmerna. 0 från början: HDR räknas om till vanlig bild, och
 * det görs den också när det inte går. Vilken tråd som helst.
 * - dope_show_metal: 1 när skärmens maximumPotentialExtendedDynamicRangeColorComponentValue är över 1,
 *   och ska sägas igen när fönstret byter skärm. Lagret ställs om i huvudtråden genom dess huvudkö, så
 *   körslingan måste gå. Tills den gör det räknas bilden om som förut.
 * - dope_show_wayland: får vara 1 jämt. Spelaren frågar själv servern om skärmen är i HDR, och följer
 *   med när fönstret flyttas. Programmet får inte själv ha en wp_color_management_surface_v1 på ytan,
 *   för då bryter servern förbindelsen. Qt har ingen om fönstret inte har fått en färgrymd i sitt
 *   QSurfaceFormat.
 * - dope_show_windows: kan alltid vara 1. Spelaren ser själv om fönstrets skärm är i HDR-läge, och
 *   följer med när den ändras eller fönstret flyttas. Bilden läggs med DirectComposition ovanpå
 *   fönstrets egen yta och bakom dess barnfönster, så programmet får inte ha något eget där. Kräver
 *   Windows 10 1709 och WGL_NV_DX_interop2. Går det inte räknas bilden om som förut.
 * - dope_show_android: 1 när Display.getHdrCapabilities() har HDR10. Kräver Android 9.
 * - Gör ingen skillnad med dope_show_x11, för X11 har ingen HDR, och inte med dope_show_mac. */
void dope_show_hdr(dope_show *show, int32_t on);
/* 1 visar svart medan spelaren går vidare, 0 visar bilden igen. */
void dope_show_black(dope_show *show, int32_t on);
/* Efter 1 ritas inget förrän dope_show_resume, så att fönstret går att ändra och vyn att släppa.
 * Filmen går vidare. 0 om bilden som ritades inte blev klar på timeout_ms, och då är inget pausat.
 * Varje paus som gav 1 behöver sin egen dope_show_resume. */
int32_t dope_show_pause(dope_show *show, int32_t timeout_ms);
void dope_show_resume(dope_show *show);
/* Hur visningen går. Tiderna från longest_ms och nedåt gäller den bild som kom längst efter den förra
 * sedan den senaste frågan, och visar vad den väntade på. */
typedef struct {
    uint64_t shown;    /* nya bilder som har visats. Med dope_show_metal de som verkligen har synts */
    uint64_t drawn;    /* allt som har ritats, också omritningar och svart */
    double waiting_ms; /* så länge har en bild väntat på att visas, som under en paus. 0 är ingen */
    double longest_ms; /* längsta tiden mellan två bilder, också när spelaren själv stod still */
    double late_ms;    /* tråden väcktes så mycket för sent */
    double lock_ms;    /* väntan på sammanhangets lås */
    double draw_ms;
    double swap_ms;    /* med väntan på dope_show_lock, eller på en ledig yta med dope_show_metal */
    double upload_ms;  /* den del av draw_ms som la bilden hos kortet. 0 när inget behövde läggas dit */
    int32_t running;   /* 0 när tråden har slutat för ett fel, eller när inget har gått att visa på 5 s */
    int32_t reserved;
} dope_show_numbers;
/* size är sizeof(dope_show_numbers). */
void dope_show_get(dope_show *show, dope_show_numbers *numbers, size_t size);
/* Väntar tills tråden har slutat. Ska göras i fönstrets tråd, medan sammanhanget finns kvar. NULL
 * går bra. */
void dope_show_free(dope_show *show);
/* Ett lås för alla sammanhang i programmet, som spelaren tar runt varje byte av buffert. Programmet
 * tar det runt update, setView och clearDrawable. 1 när det togs, 0 när timeout_ms gick ut. Under
 * noll väntar hur länge som helst. Får inte tas två gånger av samma tråd. */
int32_t dope_show_lock(int32_t timeout_ms);
void dope_show_unlock(void);

#ifdef __APPLE__
/* Ritning med Metal på macOS, iOS och tvOS. Alla anrop från en tråd i taget. */
typedef struct dope_metal dope_metal;
/* device är en id<MTLDevice>, eller NULL för systemets egen. NULL om det inte
 * går. Varför skrivs i error, om den inte är NULL. */
dope_metal *dope_metal_new(const void *device, char *error, size_t size);
/* Ritar spelarens senaste bild i rätt form med undertexter i ett CAMetalLayer,
 * med svart runt om och det från dope_overlay överst, och visar det. Storleken är i skärmens punkter. Lagrets
 * format, färgrymd och drawableSize ställs in här. 1 om det ritades, 0 om
 * lagret inte har någon ledig yta (som i bakgrunden), -1 vid fel. */
int32_t dope_metal_draw(dope_metal *metal, dope_player *player, const void *layer, int32_t width, int32_t height);
/* Spelarens senaste bild som en CVPixelBufferRef, utan undertexter, eller NULL.
 * Den som anropar släpper den. Går bra i bakgrunden, för grafikkortet används
 * inte. För bild-i-bild. */
const void *dope_copy_pixels(dope_player *player);
/* 1 när skärmen kan visa HDR. Bilder i HDR går då dit som PQ, och allt annat
 * visas som vanligt. 0 från början: HDR räknas om till vanlig bild. */
void dope_metal_hdr(dope_metal *metal, int32_t on);
void dope_metal_free(dope_metal *metal);
#endif

#ifdef __cplusplus
}
#endif
#endif
