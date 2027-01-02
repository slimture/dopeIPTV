# The site's pages, rendered from site/templates/ - what index.php,
# help/index.php, 404.php, nav.php and sitemap.php used to do on every
# request, done once per sync instead. sync-releases.sh runs it once per page
# and language:
#
#   jq -n -j -f site/render.jq --arg page index --arg lang sv ... (see there)
#
# Every rule is the PHP's, down to the byte: h() is
# htmlspecialchars(ENT_QUOTES), t() falls back to English and then to the
# key, dates and counts follow site/formats.json (what PHP's intl wrote with
# ICU 76.1, FreeBSD's), and the release notes go through the same small
# Markdown subset.
#
# Every `X as $x | ...` starts right after a `|`, `(`, `[`, `;`, `then` or
# `else`: jq 1.8 (FreeBSD's) reads `a and b as $x | c` as
# `(a and b) as $x | c`, jq 1.7 as `a and (b as $x | c)`.
#
# Placeholders in the templates: {{t:key}} a translation as it is (some hold
# markup), {{h:key}} a translation escaped, {{v:name}} a value and {{b:name}}
# a block worked out below.

$site[0] as $S | $en[0] as $E | $tr[0] as $T | $fmt[0] as $F
| ($rel[0] // {}) as $R | ($dl[0] // {}) as $D | $helpfile[0] as $HELP
# Where each feature picture shows its feature, per language (site/spots.json).
| ($spots[0] // {}) as $SP
# The legal pages (site/legal.json): their titles, and the languages they are
# written in - Swedish, which governs, and English. Every other language
# shows the English text inside its own header and footer.
| $legal[0] as $L
| "https://dopeiptv.org" as $SITE | "https://github.com/slimture/dopeIPTV" as $REPO
# A tip for the app (the support page, /support/), on dopeIPTV's own Stripe
# account: given in the tip dialog on the page (nav.js: Stripe's card form,
# Apple Pay and Google Pay, donate/donate.py) once SUPPORT_TIPS=on, else
# through a Stripe Payment Link (SUPPORT_TIP_URL). They are the server's,
# not git's: sync-releases.sh reads them from /usr/local/etc/iptv-site.conf
# and passes them here. Without either the tip says "coming soon" and
# links nowhere. What the page suggests is set beside them
# (SUPPORT_TIP_HINT). A tip is for the app and gives nothing: no key, no
# monthly support, no other way to give (November 2026).
| (($ARGS.named.tips // "") == "on") as $TIPS_ON
| ($ARGS.named.tip_url // "") as $TIP_URL
| (($ARGS.named.tip_hint // "") | if . == "" then "50 kr" else . end) as $TIP_HINT
# The tip is invited to - the header's link and heart, the front page's
# band, the footer's link - only once it is set up: until then the support
# page is there (its terms, "coming soon"), but nothing on the site asks for
# money that cannot be taken. Every one of them goes to the support page -
# as the app's heart does; its tip button opens the tip dialog there
# (data-tip-dialog).
| ($TIPS_ON or $TIP_URL != "") as $SUPPORT_ON
# The Apple app's own pages ask for nothing - no heart, no Support us, no
# payment terms, no tip dialog: the app links to them (its privacy policy;
# the App Store's support and privacy addresses), and Apple's rules (3.1.1)
# keep an app from leading to a way to pay other than its own.
| ($page | IN("apple", "apple-support", "apple-privacy", "apple-source")) as $APPLE_PAGE
| ($SUPPORT_ON and ($APPLE_PAGE | not)) as $ASKS
# The company behind dopeIPTV: in every footer and on the support page, as
# Stripe's review and the Swedish E-Commerce Act ask.
| "Solecraft AB" as $COMPANY
| "559601-3176" as $ORGNR
| "SE559601317601" as $VAT
# The footer names the town; the full address is on the About and contact
# page (linked beside it), the support page, the privacy policy and the terms.
| "Örebro" as $TOWN
| "Mogatan 21, 702 13 Örebro" as $ADDRESS
| "info@solecraft.se" as $EMAIL
# Help with the apps; the company's own matters - tips, refunds, rights, data
# protection - go to $EMAIL.
| "support@dopeiptv.org" as $SUPPORT
# The tip dialog's foot: who is paid (the logo links to the company), and
# whom to write to for more than its largest amount.
| "/solecraft-logo.svg" as $PAYEE_LOGO
| "https://solecraft.se" as $PAYEE_URL
# dopeIPTV for iPhone, iPad and Apple TV: an app of its own, apart from the
# computer's (site/apple.json). While its App Store address is empty the
# site says it is coming - the front page's line over the headline, its
# page /apple/, the menu's row; set it there and the same places point to
# the App Store, and nothing else changes. Only an address on Apple's own
# store is taken.
| ((($ARGS.named.apple // [{}])[0] // {}) | if type == "object" then . else {} end) as $APPLE
| ($APPLE.app_store // "" | tostring
   | if test("^https://apps\\.apple\\.com/[A-Za-z0-9/._~?=&%-]+$") then . else "" end) as $APPLE_STORE
# dopeIPTV for Android: an app of its own too (site/android.json). While its
# Google Play address is empty its page, /android/, says it is in beta and
# has a waiting list of its own; only an address on Google Play is taken.
| ((($ARGS.named.android // [{}])[0] // {}) | if type == "object" then . else {} end) as $ANDROID
| ($ANDROID.play_store // "" | tostring
   | if test("^https://play\\.google\\.com/store/apps/details\\?id=[A-Za-z0-9._]+$") then . else "" end) as $PLAY_STORE
# Its id in the App Store - digits alone - for Safari's Smart App Banner on
# the Apple pages, and only once the app is there.
| ($APPLE.app_id // "" | tostring
   | if $APPLE_STORE != "" and test("^[0-9]{6,12}$") then . else "" end) as $APPLE_ID
# The FFmpeg releases the Apple app has included, the newest first, for
# /apple/source/ (apple.json's source): only a release whose version, day,
# key and files are what they should be, each file a plain name in its
# release's folder with its size and SHA-256 - nothing else reaches the page.
| ([($APPLE.source // []) | if type == "array" then .[] else empty end
    | select(type == "object")
    | select((.version | type) == "string" and (.version | test("^[0-9]{1,3}(\\.[0-9]{1,3}){0,2}$")))
    | select((.added | type) == "string" and (.added | test("^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$")))
    | select((.key | type) == "string" and (.key | test("^[0-9A-F]{40}$")))
    | . as $r
    | [($r.files // []) | if type == "array" then .[] else empty end | select(type == "object")
       | select((.name | type) == "string" and (.name | test("^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")))
       | select(.kind | IN("source", "signature", "script", "licence"))
       | select((.size | type) == "number" and .size > 0 and .size < 1073741824)
       | select((.sha256 | type) == "string" and (.sha256 | test("^[0-9a-f]{64}$")))
       | {name, kind, size: (.size | floor), sha256}] as $files
    | select([$files[] | select(.kind == "source")] | length == 1)
    | {version: $r.version, added: $r.added, key: $r.key, files: $files}]) as $APPLE_SOURCES
# What people say (the front page's #reviews): the reviews an admin let the
# site show, from the site's reviews.json (donate/reviews.py, read by
# sync-releases.sh) - their stars, words, name, language and month, each
# looked at again here: nothing else of a review reaches the page. The
# average and count include all moderated ratings, even those without text.
| ((($ARGS.named.reviews // [{}])[0] // {}) | if type == "object" then . else {} end) as $RV
| ([($RV.reviews // []) | if type == "array" then .[] else empty end
    | select(type == "object")
    | select((.stars | type) == "number" and .stars == (.stars | floor) and .stars >= 1 and .stars <= 5)
    | {stars: .stars,
       text: (.text | if type == "string" then .[:1000] else "" end),
       name: (.name | if type == "string" then (gsub("[\\r\\n\\t]"; " ") | .[:40]) else "" end),
       lang: (.lang | if type == "string" and test("^[a-z]{2}$") then . else "en" end),
       month: (.month | if type == "string" and test("^[0-9]{4}-(0[1-9]|1[0-2])$") then . else "" end)}]
   | .[:60]) as $REVIEWS
| ($RV.n | if type == "number" and . >= 0 and . < 1e9 then floor else 0 end) as $RV_N
| ($RV.avg | if type == "number" and . >= 1 and . <= 5 then . else null end) as $RV_AVG

# -- the PHP helpers ---------------------------------------------------------

| def h: tostring | gsub("&"; "&amp;") | gsub("\""; "&quot;")
    | gsub("'"; "&#039;") | gsub("<"; "&lt;") | gsub(">"; "&gt;");
  # A text's [beta]...[/beta] is what it says while the Apple app is in beta;
  # its [store] becomes a link to the App Store once the app is there.
  def beta_or_store:
    if type != "string" or (contains("[beta]") or contains("[store]") | not) then .
    elif $APPLE_STORE == "" then gsub("\\[/?beta\\]|\\[store\\]"; "")
    else gsub("\\[beta\\].*?\\[/beta\\]"; ""; "m")
      | gsub("\\[store\\]"; "<a href=\"\($APPLE_STORE | h)\" rel=\"noopener\">\(($T.apple_store_btn // $E.apple_store_btn) | h)</a>")
    end;
  # The Android app's own texts (android_*) say it until that app is on
  # Google Play, whatever the Apple one's state is.
  def t($k): $T[$k] // $E[$k] // $k
    | if ($k | startswith("android_")) and type == "string" then
        (if $PLAY_STORE == "" then gsub("\\[/?beta\\]"; "") else gsub("\\[beta\\].*?\\[/beta\\]"; ""; "m") end)
      else beta_or_store end;
  # PHP's idea of an empty value: what `if ($x)` and empty() skip.
  def truthy: . != null and . != false and . != "" and . != "0" and . != 0
    and . != [] and . != {};
  def url($path; $code):
    $SITE + $path + (if $code == "en" then "" else "?lang=" + ($code | @uri) end);
  def expand($v; $b):
    gsub("\\{\\{(?<op>[thvb]):(?<k>[A-Za-z0-9_]+)\\}\\}";
      if .op == "t" then t(.k)
      elif .op == "h" then t(.k) | h
      elif .op == "v" then ($v[.k] // error("render.jq: no value \(.k)"))
      else ($b[.k] // error("render.jq: no block \(.k)")) end);

# -- dates and counts in the reader's own format (fmt_date, fmt_count) -------

  def localdigits($digits):
    ($digits | explode) as $d
    | explode | map(if . >= 48 and . <= 57 then $d[. - 48] else . end) | implode;
  def pad2: tostring | if length < 2 then "0" + . else . end;
  def fmt_date_in($iso; $lang):
    # A day alone ("2026-11-21", the transparency page's) is that day's start.
    (try ($iso | if test("^[0-9]{4}-[0-9]{2}-[0-9]{2}$") then . + "T00:00:00Z" else . end | fromdateiso8601)
     catch null) as $ts
    | if $ts == null then ""
      elif ($F.formats[$lang] // null) == null then $ts | strftime("%Y-%m-%d")
      else
        $F.formats[$lang] as $f
        | ($ts | gmtime) as $g
        | [$f.date[] as [$kind, $x]
           | if $kind == "lit" then $x
             elif $x == "MMM" then $f.mmm[$g[1]]
             else (if $x == "d" then $g[2] | tostring
                   elif $x == "dd" then $g[2] | pad2
                   elif $x == "M" then $g[1] + 1 | tostring
                   elif $x == "MM" then $g[1] + 1 | pad2
                   else $g[0] | tostring end)
                  | localdigits($f.date_digits)
             end] | add
      end;
  def fmt_date($iso): fmt_date_in($iso; $lang);
  def group($sep; $size2):
    if length <= 3 then .
    else .[:-3] as $head | .[-3:] as $tail
      | [$head | range(length; 0; -$size2) as $e
          | .[(if $e - $size2 < 0 then 0 else $e - $size2 end):$e]]
      | reverse | join($sep) + $sep + $tail
    end;
  def fmt_count($n):
    ($n | tostring) as $s
    | ($F.formats[$lang] // null) as $f
    | if $f == null then $s
      elif ($s | length) >= $f.group_from then $s | group($f.group; $f.group2) | localdigits($f.digits)
      else $s | localdigits($f.digits) end;

# -- the release notes: index.php's render_notes() -----------------------------
# PCRE without the u flag: \s is ASCII whitespace only, so the classes are
# spelled out rather than left to jq's Unicode-wide \s.

  def ws: "[ \\t\\n\\x0B\\f\\r]";
  def rtrim_php: sub("[ \\t\\n\\r\\x00\\x0B]+$"; "");
  def trim_php: sub("^[ \\t\\n\\r\\x00\\x0B]+"; "") | rtrim_php;
  def inline:
    h
    | gsub("`(?<a>[^`]+)`"; "<code>\(.a)</code>")
    | gsub("\\*\\*(?<a>[^*]+)\\*\\*"; "<strong>\(.a)</strong>")
    | gsub("\\[(?<a>[^\\]]+)\\]\\((?<u>https?:&#0*39;?[^) \\t\\n\\x0B\\f\\r]*|https?://[^) \\t\\n\\x0B\\f\\r]+)\\)";
        (.u | gsub("&(?<e>amp|quot|#0*39|lt|gt);";
                   {"amp": "&", "quot": "\"", "lt": "<", "gt": ">"}[.e] // "'")) as $href
        | if ($href | test("^https?://"; "i"))
          then "<a href=\"\($href | h)\" rel=\"noopener\">\(.a)</a>"
          else "[\(.a)](\(.u))" end);
  def flush:
    if (.para | length) > 0
    then .out += "<p>" + (.para | join(" ") | inline) + "</p>\n" | .para = []
    else . end;
  def close_list:
    if .in_list then .out += "</ul>\n" | .in_list = false else . end;
  # preg_replace()'s reading of its replacement: $n, ${n} and \n are groups.
  # The pattern has none of its own, so group 0 is the "</li>\n" it matched.
  def php_replacement:
    gsub("\\$\\{(?<n>[0-9][0-9]?)\\}|\\$(?<m>[0-9][0-9]?)|\\\\(?<k>[0-9][0-9]?)";
      if ((.n // .m // .k) | tonumber) == 0 then "</li>\n" else "" end);
  def render_notes:
    reduce splits("\r\n|\n|\r|\u000b|\u000c|\u0085") as $line
      ({out: "", in_list: false, para: []};
       ($line | rtrim_php) as $t
       | if $t == "" then flush | close_list
         elif ($t | test("^##" + ws + "+dopeIPTV(?![A-Za-z0-9_])"; "i")) then .
         elif ($t | test("^###" + ws + "+")) then
           ($t | capture("^###" + ws + "+(?<x>.*)$").x) as $x
           | flush | close_list | .out += "<h3>" + ($x | inline) + "</h3>\n"
         elif ($t | test("^>")) then
           ($t | capture("^>" + ws + "?(?<x>.*)$").x) as $x
           | flush | close_list | .out += "<blockquote>" + ($x | inline) + "</blockquote>\n"
         elif ($t | test("^[-*]" + ws + "+")) then
           ($t | capture("^[-*]" + ws + "+(?<x>.*)$").x) as $x
           | flush
           | (if .in_list then . else .out += "<ul>\n" | .in_list = true end)
           | .out += "<li>" + ($x | inline) + "</li>\n"
         elif .in_list and ($line | test("^" + ws + "+[^ \\t\\n\\x0B\\f\\r]")) then
           (" " + ($t | trim_php | inline) + "</li>\n" | php_replacement) as $r
           | .out |= (if endswith("</li>\n") then .[:-6] + $r else . end)
         else .para += [$t | trim_php] end)
    | flush | close_list | .out;

# -- shared pieces ---------------------------------------------------------------

  def hreflang($path):
    ([$avail[] as $c
      | "<link rel=\"alternate\" hreflang=\"\($c | h)\" href=\"\(url($path; $c) | h)\">\n"]
     | add)
    + "<link rel=\"alternate\" hreflang=\"x-default\" href=\"\($SITE + $path | h)\">\n";
  # The tip dialog's words (nav.js), on every page while it is on. The
  # amounts, the currencies and Stripe's publishable key come from the
  # service (/pay/config).
  def tip_i18n:
    if ($TIPS_ON | not) or $APPLE_PAGE then "" else
      "<div id=\"tip-i18n\" hidden"
      + ([[["title", "support_btn"], ["sub", "tip_sub"], ["other", "tip_other"], ["othershort", "tip_other_short"],
           ["currency", "tip_currency"], ["cont", "tip_continue"], ["email", "tip_email"], ["pay", "tip_pay"],
           ["busy", "tip_busy"], ["lock", "support_stripe"], ["back", "tip_back"],
           ["thanks", "support_thanks"], ["receipt", "tip_receipt"], ["failed", "tip_failed"],
           ["emailmissing", "tip_email_missing"], ["range", "tip_range"],
           ["close", "tip_close"], ["loading", "support_loading"],
           ["apple", "tip_apple"], ["google", "tip_google"], ["card", "tip_card"],
           ["payeenote", "tip_payee_note"], ["more", "tip_more"]][]
          | . as [$k, $key] | " data-\($k)=\"\(t($key) | h)\""] | add)
      + " data-payee=\"\($COMPANY | h)\" data-payeelogo=\"\($PAYEE_LOGO | h)\" data-payeeurl=\"\($PAYEE_URL | h)\""
      + " data-moremail=\"\($EMAIL | h)\""
      + " data-lang=\"\($lang | h)\"></div>\n"
    end;
  # Feedback from the footer's link (nav.js): its words, on every page.
  def feedback_i18n:
    "<div id=\"feedback-i18n\" hidden"
    + ([[["title", "fbs_title"], ["intro", "fbs_intro"], ["topic", "fbs_topic"], ["bug", "fbs_t_bug"],
         ["idea", "fbs_t_idea"], ["like", "fbs_t_like"], ["question", "fbs_t_question"], ["where", "fbs_where"],
         ["app", "fbs_app"], ["site", "fbs_site"], ["ph", "fbs_ph"], ["send", "fbs_send"], ["sent", "fbs_sent"],
         ["failed", "fbs_failed"], ["wait", "fbs_wait"], ["privacy", "fbs_privacy"], ["close", "tip_close"],
         ["answer", "fbs_answer"], ["answernote", "fbs_answer_note"], ["sentanswer", "fbs_sent_answer"],
         ["toanswers", "fbs_to_answers"]][]
        | . as [$k, $key] | " data-\($k)=\"\(t($key) | h)\""] | add)
    + "></div>\n";
  # The Apple app's devices as the menu's icons are drawn: 24 units, a 1.8
  # line, round ends (README, "One look everywhere").
  def apple_icon($k):
    {phone: "<rect x=\"7\" y=\"2.5\" width=\"10\" height=\"19\" rx=\"2.6\"/><path d=\"M10.8 18.6h2.4\"/>",
     tablet: "<rect x=\"4\" y=\"3\" width=\"16\" height=\"18\" rx=\"2.6\"/><path d=\"M10.9 18.2h2.2\"/>",
     tv: "<rect x=\"2.5\" y=\"4.5\" width=\"19\" height=\"12.5\" rx=\"2.2\"/><path d=\"M8.5 20.5h7\"/>",
     devices: "<rect x=\"2.5\" y=\"4.5\" width=\"13\" height=\"10\" rx=\"1.8\"/><path d=\"M5.5 18.5h7\"/><rect x=\"16.5\" y=\"8.5\" width=\"5\" height=\"11\" rx=\"1.4\"/>"}[$k];
  def apple_svg($k; $cls):
    "<svg class=\"\($cls)\" viewBox=\"0 0 24 24\" aria-hidden=\"true\" focusable=\"false\">\(apple_icon($k))</svg>";
  # Safari's Smart App Banner on the Apple pages, once the app has its id in
  # the App Store (apple.json app_id); nothing before.
  def apple_banner:
    if $APPLE_ID == "" then "" else "<meta name=\"apple-itunes-app\" content=\"app-id=\($APPLE_ID | h)\">\n" end;
  # The apps for a phone, a tablet and a TV, one section after the home
  # server: their own pictures together, then a row each - the devices and
  # one button, the test while it is in beta, its store once it is there. The
  # rows keep the names #apple and #android, for the links there are.
  # Nothing about them in the hero: that is the computer app's.
  def apps_section:
    (($ARGS.named.pics_v // "") | if test("^[A-Za-z0-9]{1,32}$") then "?v=" + . else "" end) as $q
    | def pic($light; $dark; $dev; $alt; $cls; $w; $hh):
        "        " + (if $light then "<picture class=\"\($cls)\"><source srcset=\"\($dark)\($q)\" media=\"(prefers-color-scheme: dark)\"><img src=\"\($light)\($q)\""
           else "<img class=\"\($cls)\" src=\"\($dark)\($q)\"" end)
        + " width=\"\($w)\" height=\"\($hh)\" alt=\"\(t($alt) | gsub("%DEVICE%"; $dev) | h)\" loading=\"lazy\" decoding=\"async\">"
        + (if $light then "</picture>" else "" end) + "\n";
      def row($id; $name; $store; $page; $try; $get):
        "          <li id=\"\($id)\"><h3 id=\"\($id)-h\">\(t($name) | h)</h3><a class=\"btn primary\" id=\"\($id)-go\" aria-labelledby=\"\($id)-go \($id)-h\" "
        + (if $store == "" then "href=\"\($page)\">\(t($try) | h)" else "href=\"\($store | h)\" rel=\"noopener\">\(t($get) | h)" end) + "</a></li>\n";
      (($ANDROID.front // {}).phone
        | if type == "object" and ([.light, .dark] | all(type == "string" and test("^/android/shots/[A-Za-z0-9_-]{1,80}\\.webp$")))
          then pic(.light; .dark; t("android_phone"); (.alt // "apple_alt_home"); "apsec-phone apsec-phone-2"; 660; 1467) else "" end) as $phone
    | "  <section id=\"apps\" class=\"apsec\" aria-labelledby=\"apsec-h\">\n"
      + "    <div class=\"wrap apsec-grid\">\n"
      + "      <div class=\"apsec-text\">\n"
      + "        <h2 id=\"apsec-h\">\(t("apps_h") | h)</h2>\n"
      + "        <p class=\"apsec-lede\">\(t("apps_p") | h)</p>\n"
      + "        <ul class=\"apsec-rows\">\n"
      + row("apple"; "apple_short"; $APPLE_STORE; "/apple/"; "apple_news_go"; "apple_store_btn")
      + row("android"; "apps_android"; $PLAY_STORE; "/android/"; "android_go"; "android_play_btn")
      + "        </ul>\n"
      + "      </div>\n"
      + "      <div class=\"apsec-stage\">\n"
      + pic(null; "/apple/shots/appletv-guide-dark.webp"; "Apple TV"; "apple_alt_guide"; "apsec-tv"; 1920; 1080)
      + pic("/apple/shots/ipad-home-light.webp"; "/apple/shots/ipad-home-dark.webp"; "iPad"; "apple_alt_home"; "apsec-ipad"; 1376; 1032)
      + $phone
      + pic("/apple/shots/iphone-channels-light.webp"; "/apple/shots/iphone-channels-dark.webp"; "iPhone"; "apple_alt_channels"; "apsec-phone"; 660; 1428)
      + "      </div>\n"
      + "    </div>\n"
      + "  </section>\n\n";
  def nav($current):
    ($current == "home") as $home
    | (if $home then "" else "/" end) as $base
    | (if $current == "help" then "/help/"
       elif $current == "features" then "/features/"
       elif $current == "transparency" then "/transparency/"
       elif $current == "apple" then "/apple/"
       elif $current == "android" then "/android/"
       elif $current == "player" then "/player/"
       elif $current == "player-tech" then "/player/tech/"
       elif $current == "server" then "/server/"
       elif $current == "apple-support" then "/apple/support/"
       elif $current == "apple-source" then "/apple/source/"
       elif ($L.paths[$current] // null) != null then $L.paths[$current]
       elif ($L.pages | index($current)) != null then "/\($current)/"
       else "/" end) as $self
    # The Apple app's pages have a menu of their own: the app, its help and
    # its privacy policy - nothing of the computer app's (its features, the
    # home server, its download). The app opens them (its privacy policy,
    # FFmpeg's source) in Safari, so for a visitor no page sent - and one
    # from Apple's own sites - the logo, the menu, the language and the
    # footer keep them among the Apple pages: the logo leads to /apple/.
    # Who came from the rest of the site, a search or another site gets the
    # whole site's instead: both are in the page, the Apple part's marked
    # .ap-mine and the site's .ap-site, and public/apple-way.js says before
    # the page is drawn which shows (style.css). Without it, the Apple part.
    # The Android app's page the same way: the app and its privacy policy
    # (public/android/privacy/, which the app opens and Google Play names).
    | ($current | IN("apple", "apple-support", "apple-privacy", "apple-source")) as $apple
    | ($current == "android") as $android
    | ($apple or $android) as $part
    | (if $home or $current == "apple" or $android then "#top" elif $apple then "/apple/" else "/" end) as $brand
    | (if $current == "apple-source" then "apple" else $current end) as $current
    | [["/apple/", "iPhone & Apple TV", "apple"],
       ["/apple/support/", t("nav_help"), "apple-support"],
       ["/apple/privacy/", t("foot_privacy"), "apple-privacy"]] as $applelinks
    | [["/android/", t("android_short"), "android"],
       ["/android/privacy/", t("foot_privacy"), "android-privacy"]] as $androidlinks
    | [[$base + "#features", t("nav_features"), "features"],
       [$base + "#download", t("nav_download"), ""],
       ["/server/", t("chip_server"), "server"],
       ["/apple/", "iPhone & Apple TV", "apple"],
       ["/android/", t("android_short"), "android"],
       ["/help/", t("nav_help"), "help"]] as $sitelinks
    # No GitHub here: a word most visitors do not know, in the one row every
    # one of them reads. The footer has it for whoever looks for the source.
    | def cur($key): $key != "" and $key == $current;
    # On an Apple page the site's own links mark the Apple app's as current.
    def scur($key): if $apple then $key == "apple" else cur($key) end;
    # The bar's links are the menu's, in its order and words (README, "One
    # look everywhere"): Features, Help, then Support, gathered at the end
    # with the language and the blue Download button - one group, the logo
    # alone on the other side. Text only in the bar, but for Help, which
    # stands out with its mark in the accent - where to go when stuck - as
    # Support has its heart; the menu's rows carry icons, a list read
    # downwards.
    # The home server is not in the bar: dopeIPTV is a player first, and
    # the server has its section on the front page, the menu's last row
    # and the footer.
    def navlink($cls; $iscur):
      . as [$href, $label, $key]
      | ($key | IN("help", "apple-support")) as $help
      | "      <a class=\"navlink\(if $help then " navhelp" else "" end)\($cls)\" href=\"\($href | h)\"\(if $iscur then " aria-current=\"page\"" else "" end)>"
        + (if $help then "<svg class=\"help-ico\" viewBox=\"0 0 24 24\" aria-hidden=\"true\" focusable=\"false\"><circle cx=\"12\" cy=\"12\" r=\"8.5\"/><path d=\"M9.6 9.4a2.5 2.5 0 0 1 4.8.9c0 1.7-2.4 2.2-2.4 3.7M12 17.2h.01\"/></svg>" else "" end)
        + "\($label | h)</a>\n";
    ([$sitelinks[] | select(.[2] | IN("features", "apple", "android", "help"))] as $barsite
     | if $part then
         [(if $apple then $applelinks else $androidlinks end)[] | navlink(" ap-mine"; cur(.[2]))] + [$barsite[] | navlink(" ap-site"; scur(.[2]))]
       else [$barsite[] | navlink(""; cur(.[2]))] end
     | add) as $navlinks
    # The menu's rows: an icon in a tinted square and the words (no chevron:
    # it reads as a submenu, and each row goes straight to its page).
    # On a phone or tablet the download row sends the link to a computer
    # instead (menu-phone / menu-desk, nav.js): the one row an iPhone or iPad
    # app of dopeIPTV's own takes over once there is one.
    | def mrow($cls; $href; $label; $icon; $extra):
        "          <a role=\"menuitem\" class=\"navmenu-item\($cls)\" href=\"\($href | h)\"\($extra)><span class=\"mi-ico\" aria-hidden=\"true\"><svg viewBox=\"0 0 24 24\" focusable=\"false\">\($icon)</svg></span><span class=\"mi-t\">\($label | h)</span></a>\n";
    {features: "<rect x=\"3.5\" y=\"3.5\" width=\"7\" height=\"7\" rx=\"1.6\"/><rect x=\"13.5\" y=\"3.5\" width=\"7\" height=\"7\" rx=\"1.6\"/><rect x=\"3.5\" y=\"13.5\" width=\"7\" height=\"7\" rx=\"1.6\"/><rect x=\"13.5\" y=\"13.5\" width=\"7\" height=\"7\" rx=\"1.6\"/>",
     download: "<path d=\"M12 4v11m0 0-4.5-4.5M12 15l4.5-4.5M5 19.5h14\"/>",
     send: "<path d=\"M20.5 3.5 10 14M20.5 3.5l-6.6 17-3.9-6.5-6.5-3.9z\"/>",
     help: "<circle cx=\"12\" cy=\"12\" r=\"8.5\"/><path d=\"M9.6 9.4a2.5 2.5 0 0 1 4.8.9c0 1.7-2.4 2.2-2.4 3.7M12 17.2h.01\"/>",
     heart: "<path d=\"M12 21s-7.5-4.6-9.6-9.2C.9 8.4 3 4.5 6.9 4.5c2.1 0 3.6 1.1 5.1 3 1.5-1.9 3-3 5.1-3 3.9 0 6 3.9 4.5 7.3C19.5 16.4 12 21 12 21z\"/>",
     server: "<path d=\"M3.5 10.5 12 4l8.5 6.5V19a1.5 1.5 0 0 1-1.5 1.5H5A1.5 1.5 0 0 1 3.5 19z\"/><rect x=\"8\" y=\"11\" width=\"8\" height=\"5.5\" rx=\"1.2\"/><path d=\"M10.5 19h3\"/>",
     privacy: "<path d=\"M12 3.2 19.5 6v5.6c0 4.4-3.1 8.1-7.5 9.2-4.4-1.1-7.5-4.8-7.5-9.2V6z\"/>",
     apple: apple_icon("devices"),
     android: apple_icon("phone")} as $ICON
    | def mcur($key): if cur($key) then " is-current" else "" end;
    def macur($key): if cur($key) then " aria-current=\"page\"" else "" end;
    def scls($key): (if scur($key) then " is-current" else "" end) + (if $part then " ap-site" else "" end);
    def sacur($key): if scur($key) then " aria-current=\"page\"" else "" end;
    def sx: if $part then " ap-site" else "" end;
    ((if $apple then
       mrow(mcur("apple") + " ap-mine"; "/apple/"; t("apple_short"); $ICON.apple; macur("apple"))
       + mrow(mcur("apple-support") + " ap-mine"; "/apple/support/"; t("nav_help"); $ICON.help; macur("apple-support"))
       + mrow(mcur("apple-privacy") + " ap-mine"; "/apple/privacy/"; t("foot_privacy"); $ICON.privacy; macur("apple-privacy"))
     elif $android then
       mrow(mcur("android") + " ap-mine"; "/android/"; t("android_short"); $ICON.android; macur("android"))
       + mrow(" ap-mine"; "/android/privacy/"; t("foot_privacy"); $ICON.privacy; "")
     else "" end)
     + mrow(scls("features"); $base + "#features"; t("nav_features"); $ICON.features; sacur("features"))
     + mrow(" menu-desk" + sx; $base + "#download"; t("nav_download"); $ICON.download; "")
     + mrow(" menu-phone" + sx; "/#download"; t("menu_send_link"); $ICON.send;
            " data-send-link data-copied=\"\(t("dl_phone_copied") | h)\"")
     + mrow(scls("help"); "/help/"; t("nav_help"); $ICON.help; sacur("help"))
     # The Apple app's page, as long as the app is apart from this one.
     + mrow(scls("apple"); "/apple/"; t("apple_short"); $ICON.apple; sacur("apple"))
     + mrow(scls("android"); "/android/"; t("android_short"); $ICON.android; sacur("android"))
     + mrow(scls("server"); "/server/"; t("chip_server"); $ICON.server; sacur("server"))) as $menuitems
    # Support: a quiet link beside the others, to the support page.
    | "      <a class=\"navlink navsupport\(sx)\" href=\"/support/\"\(if $current == "support" then " aria-current=\"page\"" else "" end)><svg class=\"heart\" viewBox=\"0 0 24 24\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M12 21s-7.5-4.6-9.6-9.2C.9 8.4 3 4.5 6.9 4.5c2.1 0 3.6 1.1 5.1 3 1.5-1.9 3-3 5.1-3 3.9 0 6 3.9 4.5 7.3C19.5 16.4 12 21 12 21z\"/></svg>\(t("support_nav") | h)</a>\n" as $navsupport
    | mrow(" navsupport" + mcur("support") + sx; "/support/"; t("support_nav"); $ICON.heart; macur("support")) as $menusupport
    # Under the rows, small: feedback and the rules, without scrolling to
    # the footer - on the Apple app's pages its own: FFmpeg's source, the
    # one of them the rows have no place for.
    | ((if $apple then
         "          <div class=\"navmenu-foot ap-mine\"><a href=\"/apple/source/\">\(t("apple_ffmpeg_link") | h)</a></div>\n"
       else "" end)
      + ("          <div class=\"navmenu-foot\(sx)\"><a href=\"/about/#contact\" data-feedback>\(t("foot_feedback") | h)</a><span aria-hidden=\"true\">·</span><a href=\"/privacy/\">\(t("foot_privacy") | h)</a><span aria-hidden=\"true\">·</span><a href=\"/transparency/\">\(t("foot_transparency") | h)</a><span aria-hidden=\"true\">·</span><a href=\"/terms/\">\(t("foot_terms") | h)</a></div>\n")) as $menufoot
    # ...and on a phone, where the links fold into the menu, a heart of its
    # own in the header, one tap from anywhere.
    | "      <a class=\"navheart\(sx)\" href=\"/support/\" aria-label=\"\(t("support_nav") | h)\" title=\"\(t("support_nav") | h)\"><svg viewBox=\"0 0 24 24\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M12 21s-7.5-4.6-9.6-9.2C.9 8.4 3 4.5 6.9 4.5c2.1 0 3.6 1.1 5.1 3 1.5-1.9 3-3 5.1-3 3.9 0 6 3.9 4.5 7.3C19.5 16.4 12 21 12 21z\"/></svg></a>\n" as $navheart
    | (if ($avail | length) > 1 then
         "      <details class=\"langpick\" id=\"langPick\" name=\"hdrmenu\">\n"
         + "        <summary aria-label=\"\(t("lang_label") | h)\" title=\"\($S.names[$lang] // $lang | h)\">\n"
         + "          <span class=\"langpick-cur\"><span class=\"langpick-globe\">🌐</span><span class=\"langpick-name\">\($lang | ascii_upcase | h)</span></span>\n"
         + "          <span class=\"langpick-caret\" aria-hidden=\"true\">▾</span>\n"
         + "        </summary>\n"
         + "        <div class=\"langpick-menu\" role=\"menu\">\n"
         + ([$avail[] as $c
             | "          <a role=\"menuitem\" class=\"langpick-item\(if $c == $lang then " is-current" else "" end)\" href=\"\($self + "?lang=" + ($c | @uri) | h)\"\(if $c == $lang then " aria-current=\"true\"" else "" end)>\($S.names[$c] // $c | h)</a>\n"]
            | add)
         + "        </div>\n"
         + "      </details>\n"
       else "" end) as $langpick
    | ($navtpl
       # Support: on the site's pages, and in the site's part of an Apple
       # page - never in the Apple part's, which the app opens.
       | ($ASKS or ($apple and $SUPPORT_ON)) as $asks
       | expand({brand_href: $brand, nav_base: $base};
                {navlinks: ($navlinks + (if $asks then $navsupport + $navheart else "" end)),
                 brand_site: (if $part then " data-site-href=\"/\"" else "" end),
                 langpick: $langpick,
                 # The computer app's download: never in the Apple part.
                 navbtn: (
                   "      <a class=\"btn primary\(sx)\" href=\"\($base | h)#download\"><svg class=\"btn-ico\" viewBox=\"0 0 24 24\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M12 4v11m0 0-4.5-4.5M12 15l4.5-4.5M5 19.5h14\"/></svg>\(t("nav_download_btn") | h)</a>\n"),
                 menuitems: ($menuitems + (if $asks then $menusupport else "" end) + $menufoot)}))
      + tip_i18n + feedback_i18n;
  # Every page's footer, one for all: dopeIPTV and what it is, the links in
  # three small groups, and under a hairline who makes it, where to reach
  # them and that it holds no channels - in plain sight on every page
  # (Stripe's review, the Swedish E-Commerce Act's section 8). A group is a
  # <details> open in the page: a computer, and a browser without nav.js,
  # show every link; on a phone nav.js folds them, a tap on a name opening
  # its group.
  def foot_group($head; $links; $cls):
    "      <details class=\"foot-col\($cls)\" open>\n"
    + "        <summary><h2 class=\"foot-h\">\($head | h)</h2></summary>\n"
    + "        <ul>\n"
    + ([$links[] | "          <li><a href=\"\(.[0] | h)\"\(.[2] // "")>\(.[1] | h)</a></li>\n"] | add)
    + "        </ul>\n"
    + "      </details>\n";
  def foot_group($head; $links): foot_group($head; $links; "");
  # The Apple app's pages have one of their own (nav's $apple): the app, its
  # help, its App Store page once there is one, its privacy policy and
  # FFmpeg's source - nothing of the computer app's or of the site's own
  # rules, nor the computer app's version; who makes it stays at the foot.
  def apple_foot_cols:
    foot_group(t("foot_h_app");
        [["/apple/", t("apple_short")], ["/apple/support/", t("nav_help")]]
        + (if $APPLE_STORE == "" then [] else [[$APPLE_STORE, "App Store", " rel=\"noopener\""]] end); " ap-mine")
    + foot_group(t("foot_h_legal");
        [["/apple/privacy/", t("foot_privacy")], ["/apple/source/", t("apple_ffmpeg_link")]]; " ap-mine");
  # The Android app's: the app, its page on Google Play once there is one,
  # and its privacy policy.
  def android_foot_cols:
    foot_group(t("foot_h_app");
        [["/android/", t("android_short")]]
        + (if $PLAY_STORE == "" then [] else [[$PLAY_STORE, "Google Play", " rel=\"noopener\""]] end); " ap-mine")
    + foot_group(t("foot_h_legal"); [["/android/privacy/", t("foot_privacy")]]; " ap-mine");
  # The site's own, everywhere else - and on an app's page for who came
  # from the rest of the site (nav's $apple): *cls* " ap-site" there.
  def site_foot_cols($cls; $asks):
    foot_group(t("foot_h_app");
        [["/#features", t("nav_features")], ["/#download", t("nav_download")], ["/help/", t("nav_help")],
         ["/server/", t("chip_server")], ["/apple/", t("apple_short")], ["/android/", t("android_short")],
         ["https://github.com/slimture/dopeIPTV/releases", t("footer_releases")],
         ["https://github.com/slimture/dopeIPTV", "GitHub"]]; $cls)
    + foot_group(t("foot_h_contact");
        [["/about/#contact", t("foot_feedback"), " data-feedback"], ["/about/", t("foot_about")]]
        + (if $asks then [["/support/", t("support_nav")]] else [] end); $cls)
    + foot_group(t("foot_h_legal");
        [["/privacy/", t("foot_privacy")], ["/transparency/", t("foot_transparency")],
         ["/terms/", t("foot_terms")], ["/payments/", t("foot_payments")]]; $cls);
  def site_footer:
    "<footer>\n"
    + "  <div class=\"wrap\">\n"
    + "    <div class=\"foot-top\">\n"
    + "      <div class=\"foot-brand\">\n"
    + "        <a class=\"foot-mark\" href=\"\(if $APPLE_PAGE then "/apple/\" data-site-href=\"/" elif $page == "android" then "/android/\" data-site-href=\"/" else "/" end)\"><svg class=\"logo\" viewBox=\"0 0 100 100\" aria-hidden=\"true\" focusable=\"false\"><rect width=\"100\" height=\"100\" rx=\"22\"/><path d=\"M38 28v44l36-22z\"/></svg><b>dopeIPTV</b></a>\n"
    + "        <p class=\"foot-tag\">\(t("foot_tagline") | h)</p>\n"
    + (($R.version // "" | tostring) as $v
       | if ($v | truthy) then "        <p class=\"foot-ver\(if $APPLE_PAGE or $page == "android" then " ap-site" else "" end)\">v\($v | h)</p>\n" else "" end)
    + "      </div>\n"
    + "      <nav class=\"foot-cols\">\n"
    + (if $APPLE_PAGE then apple_foot_cols + site_foot_cols(" ap-site"; $SUPPORT_ON)
       elif $page == "android" then android_foot_cols + site_foot_cols(" ap-site"; $ASKS) else site_foot_cols(""; $ASKS) end)
    + "      </nav>\n"
    + "    </div>\n"
    + "    <div class=\"foot-base\">\n"
    + "      <p class=\"foot-company\">© \($year | h) <a href=\"https://solecraft.se/\" rel=\"noopener\">\($COMPANY | h)</a> · \(t("foot_orgnr") | h) <bdi>\($ORGNR | h)</bdi> · \(t("foot_place") | gsub("%TOWN%"; $TOWN) | h) · <a href=\"mailto:\($EMAIL | h)\">\($EMAIL | h)</a></p>\n"
    + "      <p class=\"foot-note\">\(t("foot_nocontent") | h)</p>\n"
    + "    </div>\n"
    + "  </div>\n"
    + "</footer>\n";
  def common:
    {lang: ($lang | h),
     # A nought and a one that stand alone, in the reader's own digits.
     n0: ("0" | localdigits((($F.formats[$lang] // {}).digits) // "0123456789")),
     n1: ("1" | localdigits((($F.formats[$lang] // {}).digits) // "0123456789")),
     dir: (if ($S.rtl | index($lang)) then "rtl" else "ltr" end),
     locale: ($S.locale[$lang] // "en_US" | h),
     css: ($asset_urls["/style.css"] | h), navjs: ($asset_urls["/nav.js"] | h),
     appjs: ($asset_urls["/app.js"] | h), helpjs: ($asset_urls["/help.js"] | h),
     featjs: ($asset_urls["/features.js"] // "/features.js" | h),
     # Without a hash (an older sync-releases.sh) still the file, not "null".
     eventsjs: ($asset_urls["/events.js"] // "/events.js" | h),
     # The Apple app's and the Android app's pages decide, before they are drawn, whose header and
     # footer show (public/apple-way.js; nav's $apple).
     apple_way: (if $APPLE_PAGE or $page == "android" then "<script src=\"\($asset_urls["/apple-way.js"] // "/apple-way.js" | h)\"></script>\n" else "" end),
     year: $year, footer: site_footer};

# -- index.php ----------------------------------------------------------------

  def dl_meta($name):
    ($name | ascii_downcase) as $n
    | ($n | contains("arm") or contains("aarch64")) as $arm
    | (if $arm then t("arch_arm") else t("arch_x86") end) as $cpu
    | (if $arm then t("arch_apple_arm") else t("arch_apple_intel") end) as $mac
    | (if $arm then "ARM64" else "x64" end) as $code
    | if $n | endswith(".dmg") then
        {os: "macOS", icon: "🍎", title: t("dl_t_dmg"), fmt: t("dl_f_dmg"), arch: $mac, rank: (if $arm then 10 else 12 end), rec: $arm,
         short: ".dmg", cpu: (if $arm then "Apple Silicon" else "Intel" end), req: "macOS 14+"}
      elif $n | endswith(".pkg") then
        {os: "macOS", icon: "🍎", title: t("dl_t_pkg"), fmt: t("dl_f_pkg"), arch: $mac, rank: (if $arm then 20 else 22 end), rec: false,
         short: ".pkg", cpu: (if $arm then "Apple Silicon" else "Intel" end)}
      elif ($n | endswith(".exe")) or ($n | endswith(".msi")) then
        {os: "Windows", icon: "🪟", title: t("dl_t_exe"), fmt: t("dl_f_exe"), arch: $cpu, rank: (if $arm then 12 else 10 end), rec: ($arm | not),
         short: (if $n | endswith(".msi") then ".msi" else ".exe" end), cpu: $code}
      elif ($n | endswith(".zip")) and ($n | contains("win")) then
        {os: "Windows", icon: "🪟", title: t("dl_t_winzip"), fmt: t("dl_f_winzip"), arch: $cpu, rank: (if $arm then 22 else 20 end), rec: ($arm | not),
         short: ".zip", cpu: $code}
      elif $n | endswith(".appimage") then
        {os: "Linux", icon: "🐧", title: t("dl_t_appimage"), fmt: t("dl_f_appimage"), arch: $cpu, rank: (if $arm then 12 else 10 end), rec: ($arm | not),
         short: "AppImage", cpu: $code}
      elif $n | endswith(".deb") then
        {os: "Linux", icon: "🐧", title: t("dl_t_deb"), fmt: t("dl_f_deb"), arch: $cpu, rank: (if $arm then 22 else 20 end), rec: false,
         short: ".deb", cpu: $code}
      elif $n | endswith(".rpm") then
        {os: "Linux", icon: "🐧", title: t("dl_t_rpm"), fmt: t("dl_f_rpm"), arch: $cpu, rank: 30, rec: false,
         short: ".rpm", cpu: $code}
      elif $n | endswith(".flatpak") then
        {os: "Linux", icon: "📦", title: t("dl_t_flatpak"), fmt: t("dl_f_flatpak"), arch: t("arch_x86"), rank: 40, rec: false,
         short: "Flatpak", cpu: "x64"}
      else {os: "Other", icon: "📦", title: $name, fmt: "", arch: "", rank: 99, rec: false, short: $name, cpu: ""}
      end;
  # One file's own bits: its size as GitHub reported it, the counted
  # address, and the checksum shown on hover.
  def dl_size: ((.sub // "") | tostring
      | (capture("(?<s>[0-9.]+[ \\t\\n\\x0B\\f\\r]?(?:KB|MB|GB|B))[ \\t\\n\\x0B\\f\\r]*$"; "i").s // ""));
  # The decimal sign: a comma where thousands are grouped with a point or a
  # space (formats.json), Persian its own.
  def dl_dec:
    ((($F.formats[$lang] // {}).group) // ",") as $g
    | if $lang == "fa" then "٫" elif $g == "," then "." else "," end;
  # A size in the reader's own way of writing a number: 157,3 MB in Swedish.
  def dl_size_l:
    dl_size as $s
    | ((($F.formats[$lang] // {}).digits) // "0123456789") as $digits
    | if $s == "" then "" else ($s | sub("\\."; dl_dec) | localdigits($digits)) end;
  def dl_href: ((.name // "" | tostring) as $name
      | (if $name != "" then "/dl.php?f=" + ($name | @uri) else (.url // "#") end));
  # Everything about a file that has no room on the page, for its tooltip -
  # never how many downloaded it: the counts stay the statistics' (dl.php),
  # not the page's.
  def dl_title:
    (._m as $m
     | [$m.title, $m.arch, dl_size_l,
        (if (.sha256 | truthy) then "SHA-256: \(.sha256)" else empty end)]
     | map(select(type == "string" and . != "")) | join(" · ")
     | " title=\"\(h)\"");
  def dl_icon:
    "<svg class=\"dlx-svg\" viewBox=\"0 0 24 24\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M12 4v12M6 11l6 6 6-6M5 20h14\"/></svg>";
  def dl_github:
    "      <div class=\"dls\">\n"
    + "        <a class=\"dl\" href=\"\($REPO | h)/releases/latest\" rel=\"nofollow\">\n"
    + "          <span class=\"meta\"><span class=\"name\">\(t("dl_all_name") | h)</span><span class=\"sub\">\(t("dl_all_sub") | h)</span></span>\n"
    + "          <span class=\"go\">\(t("dl_open") | h)</span>\n"
    + "        </a>\n"
    + "      </div>\n";
  # A card per system, side by side, all built alike so their rows line up:
  # its name, how it installs, the processor (Intel / AMD or ARM; a Mac's
  # Apple Silicon or Intel - a browser cannot tell), one button for that
  # file with its size, the format under it, and the system's other formats
  # in a list that folds out. app.js marks the visitor's own system; without
  # it the three are equal. Without :has() both files' buttons show.
  def dl_chip:
    if ._m.short == ".dmg" then ._m.cpu elif ._m.cpu == "ARM64" then "ARM" else "Intel / AMD" end;
  def dl_row:
    ._m as $m
    # The line under it without the file's ending, which its name says
    # (".zip — unzip & run"; a right-to-left language's mark before it,
    # Chinese's "——" without spaces).
    | ($m.fmt | sub("^\u200e?\\.[A-Za-z0-9]+[[:space:]]*—+[[:space:]]*"; "")) as $what
    | (if $m.cpu == "" then "" else dl_chip end) as $cpu
    | "<li><a href=\"\(dl_href | h)\" rel=\"nofollow\"\(dl_title)><b>\($m.title | h)</b><span>\([$what, ($cpu | h)] | map(select(. != "")) | join(" · "))</span><em>\(dl_size_l | h)</em></a></li>";
  # The systems' marks on the download's buttons (the Mellan design's):
  # 24 units, Apple's and Windows' filled, a terminal for Linux, a box for
  # Docker.
  def os_svg($id):
    {macos: "<path class=\"fill\" d=\"M17.1 1c.1 1.3-.5 2.6-1.3 3.5-.8.9-2.1 1.7-3.3 1.6-.2-1.3.5-2.7 1.3-3.5A5.3 5.3 0 0 1 17.1 1zM20.7 8.7c-3.6 2.2-3.1 7 .9 8.5-.6 1.7-1.7 3.4-2.8 4.7-1.9 2.3-3.5.2-6 .2s-4.1 2.1-6-.2C1 15.1 2.8 7 8.4 6.6c1.7-.1 3.2 1.1 4.3 1.1 1 0 2.8-1.3 4.5-1.2 1.7 0 2.8.8 3.5 2.2z\"/>",
     windows: "<path class=\"fill\" d=\"M2 4l8.4-1.2v8.4H2zm10-1.5L22 1v10.2H12zM2 13h8.4v8.2L2 20zm10 0h10v10l-10-1.5z\"/>",
     linux: "<rect x=\"2\" y=\"4\" width=\"20\" height=\"16\" rx=\"3\"/><path d=\"m6 9 3 3-3 3m6 0h5\"/>",
     docker: "<path d=\"M3 7l9-5 9 5v10l-9 5-9-5zM3 7l9 5 9-5m-9 5v10\"/>"}[$id] as $d
    | "<svg class=\"dlx-os-ico\" viewBox=\"0 0 24 24\" aria-hidden=\"true\" focusable=\"false\">\($d)</svg>";
  # The row of systems over the download (the Mellan design's band): a link
  # to each system's card, Docker's too. Without script the cards all show
  # and a link goes down to its own; app.js shows the one picked alone -
  # the visitor's own system first.
  # The download section on a phone or a tablet: its own app first, once it is
  # in its store (app.js shows the one for the visitor's device; never while
  # the app is in beta, when the sections above have the way to its test).
  def dl_apps:
    def card($os; $icon; $head; $words; $store; $btn):
      if $store == "" then "" else
        "      <div class=\"dl-phone dl-app\" data-app=\"\($os)\" hidden>\n"
        + "        <span class=\"dl-phone-ico\">\(apple_svg($icon; "dl-app-ico"))</span>\n"
        + "        <h3>\(t($head) | rtrimstr(".") | h)</h3>\n"
        + "        <p>\(t($words) | h)</p>\n"
        + "        <div class=\"dl-phone-act\"><a class=\"btn primary\" href=\"\($store | h)\" rel=\"noopener\">\(t($btn) | h)</a></div>\n"
        + "      </div>\n" end;
    card("ios"; "phone"; "apple_sec_h"; "apple_does_home"; $APPLE_STORE; "apple_store_btn")
    + card("android"; "phone"; "android_sec_h"; "android_sec_p"; $PLAY_STORE; "android_play_btn");
  def dl_oses:
    ($R.assets // []) as $assets
    | [("Linux", "macOS", "Windows") as $os
       | select($assets | any(dl_meta(.name // "" | tostring).os == $os))
       | {os: $os, id: ({"Linux": "linux", "macOS": "macos", "Windows": "windows"}[$os])}] as $have
    | if ($have | length) == 0 then "" else
        "        <nav class=\"dlx-oses\" aria-label=\"\(t("dl_pick_os") | h)\">"
        + ([($have + [{os: "Docker", id: "docker"}])[]
            | "<a class=\"dlx-os\" href=\"#dl-\(.id)\" data-os=\"\(.id)\">\(os_svg(.id))<span>\(.os | h)</span></a>"] | add)
        + "</nav>\n"
      end;
  # Docker's card, built as the systems' are: the server without a window
  # for a NAS or a computer that is always on, one button to its guide on
  # GitHub (docs/DOCKER.md), the image's name, more help.
  def dl_docker:
    "          <article class=\"dlx-card\" data-os=\"docker\" id=\"dl-docker\">\n"
    + "            <h3>Docker</h3>\n"
    + "            <p class=\"dlx-sub\">\(t("dl_s_docker") | h)</p>\n"
    + "            <div class=\"dlx-pick\" role=\"radiogroup\" aria-label=\"\(t("dl_pick") | h)\"><input type=\"radio\" name=\"arch-docker\" id=\"arch-docker-0\" checked><label for=\"arch-docker-0\">Intel / AMD · ARM</label></div>\n"
    + "            <div class=\"dlx-btns\">\n"
    + "              <a class=\"dlx-big\" href=\"\($REPO | h)/blob/main/docs/DOCKER.md\" rel=\"noopener\">\(os_svg("docker") | sub("dlx-os-ico"; "dlx-svg dlx-box"))<span>\(t("dl_docker_btn") | h)</span></a>\n"
    + "            </div>\n"
    + "            <div class=\"dlx-meta\"><p>ghcr.io/slimture/dopeiptv</p></div>\n"
    + "            <div class=\"dlx-foot\">\n"
    + "              <a class=\"dlx-how\" href=\"/help/#more-headless\">\(t("dl_how_more") | h)</a>\n"
    + "            </div>\n"
    + "          </article>\n";
  def downloads($version; $reldate):
    ($R.assets // []) as $assets
    | ($assets | map(. + {_m: dl_meta(.name // "" | tostring)})) as $A
    | {"Linux": "linux", "macOS": "macos", "Windows": "windows"} as $ids
    | [("Linux", "macOS", "Windows") as $os
       | ($A | map(select(._m.os == $os)) | sort_by(._m.rank)) as $g
       | select($g | length > 0)
       | $g[0]._m.short as $main
       | ($g | map(select(._m.short == $main)) | .[:2]) as $pick
       | [$pick[] | .name] as $picknames
       | {os: $os, id: $ids[$os], g: $g, pick: $pick,
          rest: ($g | map(select(.name as $nm | $picknames | any(. == $nm) | not)))}] as $groups
    | (t("dl_go") | sub("[[:space:]]*[→←][[:space:]]*$"; "")) as $btn
    | if ($groups | length) == 0 then dl_github else
        "      <div class=\"dlx\" data-how-more=\"\(t("dl_how_more") | h)\" data-close=\"\(t("lb_close") | h)\">\n"
        + "        <div class=\"dlx-cards\">\n"
        + ([$groups[] | . as $grp
            | "          <article class=\"dlx-card\" data-os=\"\($grp.id)\" id=\"dl-\($grp.id)\">\n"
              + "            <span class=\"badge dlx-yours\">\(t("dl_yours") | h)</span>\n"
              + "            <h3>\($grp.os | h)</h3>\n"
              + "            <p class=\"dlx-sub\">\(t("dl_s_\($grp.id)") | h)</p>\n"
              + "            <div class=\"dlx-pick\" role=\"radiogroup\" aria-label=\"\(t("dl_pick") | h)\">"
              + ([$grp.pick | to_entries[] | .key as $k | .value
                  | "<input type=\"radio\" name=\"arch-\($grp.id)\" id=\"arch-\($grp.id)-\($k)\"\(if $k == 0 then " checked" else "" end)><label for=\"arch-\($grp.id)-\($k)\">\(dl_chip | h)</label>"] | add)
              + "</div>\n"
              + "            <div class=\"dlx-btns\">\n"
              + ([$grp.pick | to_entries[] | .key as $k | .value
                  | "              <a class=\"dlx-big\" data-k=\"\($k)\" href=\"\(dl_href | h)\" rel=\"nofollow\"\(dl_title)>\(dl_icon)<span>\($btn | h)</span><small>\(dl_size_l | h)</small></a>\n"] | add)
              + "            </div>\n"
              + "            <div class=\"dlx-meta\">"
              + ([$grp.pick | to_entries[] | .key as $k | .value._m as $m
                  | "<p data-k=\"\($k)\">\((if $m.short == ".dmg" then [$m.short, ($m.req // "")] else [$m.short, $m.arch] end) | map(select(. != "")) | map(h) | join(" · "))</p>"] | add)
              + "</div>\n"
              + "            <div class=\"dlx-foot\">\n"
              + (if ($grp.rest | length) > 0 then
                   "              <details class=\"dlx-more\"><summary>\(t("dl_other") | h) <span class=\"n\">\($grp.rest | length | fmt_count(.))</span></summary><ul>\([$grp.rest[] | dl_row] | join(""))</ul></details>\n"
                 elif $grp.pick[0]._m.short == ".dmg" then
                   "              <p class=\"dlx-hint\">\(t("dl_which_mac") | h)</p>\n"
                 else "" end)
              + "              <a class=\"dlx-how\" href=\"/help/#start-\($grp.id)\" data-how=\"\($grp.id)\">\(t("dl_how") | h)</a>\n"
              + "            </div>\n"
              + "          </article>\n"] | add)
        + dl_docker
        + "        </div>\n"
        # The help page's install answers, for the dialog "How to install"
        # opens (app.js): the same text, kept in one place.
        + ([$groups[] | .id as $id | t("help_start_\($id)_q") as $q
            | select($q != "help_start_\($id)_q")
            | "        <template id=\"how-\($id)\" data-title=\"\($q | h)\">\(t("help_start_\($id)_a"))</template>\n"] | add // "")
        + "        <p class=\"dlx-gh\"><a href=\"\($REPO | h)/releases/latest\" rel=\"nofollow\">\(t("dl_all_name") | h)</a></p>\n"
        + "      </div>\n"
      end;
  # The band on the front page: the support page's top, small - the heart
  # icon, why in a sentence, and one button to the support page, where the
  # tip is. A soft glow behind it; the button's heart beats
  # while the band is in view (nav.js .is-live).
  # A month in the reader's own date format ("Dec 2026", "dec. 2026",
  # "2026/12"): its day and the mark beside it left out.
  def fmt_month($ym):
    (try ($ym + "-01T00:00:00Z" | fromdateiso8601) catch null) as $ts
    | if $ts == null then ""
      elif ($F.formats[$lang] // null) == null then $ym
      else
        $F.formats[$lang] as $f
        | ($ts | gmtime) as $g
        | ([$f.date[] | .[1] | IN("d", "dd")] | index(true)) as $di
        | ($f.date | if $di == null then .
                     elif $di + 1 < length then del(.[$di, $di + 1])
                     elif $di > 0 then del(.[$di - 1, $di])
                     else del(.[$di]) end) as $parts
        | [$parts[] as [$kind, $x]
           | if $kind == "lit" then $x
             elif $x == "MMM" then $f.mmm[$g[1]]
             else (if $x == "M" then $g[1] + 1 | tostring
                   elif $x == "MM" then $g[1] + 1 | pad2
                   else $g[0] | tostring end)
                  | localdigits($f.date_digits)
             end] | add // "" | sub("^[ \u00a0\u202f]+"; "") | sub("[ \u00a0\u202f]+$"; "")
      end;
  # A rating with one decimal, in the reader's own digits and decimal mark.
  def fmt_rating($x):
    ($x * 10 | round) as $t
    | ($F.formats[$lang] // null) as $f
    | (if $f == null or $f.group == "," then "." elif $f.group == "\u066c" then "\u066b" else "," end) as $dot
    | "\(($t / 10) | floor)\($dot)\($t % 10)"
    | if $f == null then . else localdigits($f.digits) end;
  def star_row($n):
    [range(0; 5) as $i
     | "<use href=\"#rv-star\" x=\"\($i * 24)\" width=\"24\" height=\"24\"\(if $i < $n then "" else " class=\"off\"" end)/>"]
    | add;
  def stars_svg($n; $cls):
    "<svg class=\"\($cls)\" viewBox=\"0 0 120 24\" role=\"img\" aria-label=\"\(t("rv_of5") | gsub("%N%"; $n | tostring) | h)\" focusable=\"false\">"
    + star_row($n) + "</svg>";
  # Match the displayed decimal. Each star spans x=2.6 to 21.4 in its 24-unit cell.
  def rating_svg($rating):
    ($rating * 10 | round) as $tenths
    | (($tenths / 10 | floor) * 24
       + (if $tenths % 10 == 0 then 0 else 2.6 + ($tenths % 10) * 1.88 end)) as $width
    | "<svg class=\"rv-rating\" viewBox=\"0 0 120 24\" aria-hidden=\"true\" focusable=\"false\">"
      + "<defs><g id=\"rv-scale\">\(star_row(5))</g>"
      + "<clipPath id=\"rv-fill\"><rect width=\"\($width * 100 | round / 100)\" height=\"24\"/></clipPath></defs>"
      + "<use href=\"#rv-scale\" class=\"off\"/><use href=\"#rv-scale\" clip-path=\"url(#rv-fill)\"/></svg>";
  # Only written reviews get cards. The rating includes every moderated
  # vote across all languages. The public file never includes private topics.
  def reviews_section:
    ($RV_N >= 5 and $RV_AVG != null) as $rated
    | ($REVIEWS | map(select(.text | test("\\S")))) as $written
    | ([$written[] | select(.lang == $lang)]
       + (if $lang == "en" then [] else [$written[] | select(.lang == "en")] end))[:6] as $cards
    | "  <section id=\"reviews\" class=\"rvw\" aria-labelledby=\"rv-h\">\n"
    + "    <div class=\"wrap\">\n"
    + (if $rated or ($cards | length) > 0 then
         "      <svg class=\"rv-defs\" aria-hidden=\"true\" focusable=\"false\"><symbol id=\"rv-star\" viewBox=\"0 0 24 24\"><path d=\"M12 2.6l2.9 6 6.5.8-4.8 4.5 1.2 6.5L12 17.2l-5.8 3.2 1.2-6.5-4.8-4.5 6.5-.8z\"/></symbol></svg>\n"
       else "" end)
    + "      <div class=\"sec-head rv-head\">\n"
    + "        <h2 id=\"rv-h\">\(t("rv_h") | h)</h2>\n"
    + (if $rated then
         fmt_rating($RV_AVG) as $avg | fmt_count($RV_N) as $n
         | "        <p class=\"rv-avg\"><span aria-hidden=\"true\">"
           + rating_svg($RV_AVG)
           + (t("rv_avg") | h | gsub("%N%"; $n) | gsub("%AVG%"; "<b class=\"rv-score\">\($avg)</b>"))
           + "</span><span class=\"rv-vh\">\(t("rv_avg_sr") | gsub("%AVG%"; $avg) | gsub("%N%"; $n) | h)</span></p>\n"
       elif ($cards | length) == 0 then "        <p class=\"rv-none\">\(t("rv_none") | h)</p>\n"
       else "" end)
    + "      </div>\n"
    + (if ($cards | length) == 0 then "" else
         "      <ul class=\"rv-list\">\n"
         + ([$cards[]
             | "        <li class=\"rv-card\">\n"
               + "          \(stars_svg(.stars; "rv-stars"))\n"
               + "          <p class=\"rv-text\" lang=\"\(.lang)\" dir=\"auto\">\(.text | h)</p>\n"
               + "          <p class=\"rv-by\"><span class=\"rv-name\" dir=\"auto\">"
               + (if .name == "" then t("rv_anon") | h else .name | h end) + "</span>"
               + (if .month == "" then "" else
                    "<time datetime=\"\(.month)\">\(fmt_month(.month) | h)</time>" end)
               + "</p>\n"
               + "        </li>\n"] | add)
         + "      </ul>\n" end)
    + "      <p class=\"rv-act\"><a class=\"btn ghost\" href=\"/about/#contact\" data-review>\(t("rv_write") | h)</a></p>\n"
    + "      <p class=\"rv-note\">\(t("rv_note") | h)</p>\n"
    + "      <div id=\"review-i18n\" hidden"
    + ([[["title", "rv_write"], ["intro", "rv_intro"], ["stars", "rv_stars"], ["of5", "rv_of5"], ["ph", "rv_ph"],
         ["words", "rv_words"], ["q1", "rv_q1"], ["q2", "rv_q2"], ["q3", "rv_q3"], ["q4", "rv_q4"], ["q5", "rv_q5"],
         ["topics", "rv_topics"], ["topics-private", "rv_topics_private"],
         ["topic-picture", "rv_topic_picture"], ["topic-stability", "rv_topic_stability"],
         ["topic-design", "rv_topic_design"], ["topic-server", "rv_topic_server"],
         ["topic-features", "rv_topic_features"], ["topic-usability", "rv_topic_usability"],
         ["name", "rv_name"], ["consent", "rv_consent"], ["send", "rv_send"], ["sent", "rv_sent"],
         ["busy", "rv_busy"], ["failed", "fbs_failed"], ["close", "tip_close"]][]
        | . as [$k, $key] | " data-\($k)=\"\(t($key) | h)\""] | add)
    + "></div>\n"
    + "    </div>\n"
    + "  </section>\n\n";
  def support_band:
      "  <section id=\"support\" class=\"pt0\">\n"
      + "    <div class=\"wrap\">\n"
      + "      <div class=\"supband supband-calm\">\n"
      + "        <img class=\"supband-icon\" src=\"/heart-icon.png?v=1\" width=\"64\" height=\"64\" alt=\"dopeIPTV\" aria-hidden=\"true\" loading=\"lazy\">\n"
      + "        <h2>\(t("support_h2") | h)</h2>\n"
      + "        <p>\(t("support_p_short") | h)</p>\n"
      + "        <a class=\"btn primary supband-btn\" href=\"/support/\"><svg class=\"supband-heart\" viewBox=\"0 0 24 24\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M12 21s-7.5-4.6-9.6-9.2C.9 8.4 3 4.5 6.9 4.5c2.1 0 3.6 1.1 5.1 3 1.5-1.9 3-3 5.1-3 3.9 0 6 3.9 4.5 7.3C19.5 16.4 12 21 12 21z\"/></svg>\(t("support_btn") | h)</a>\n"
      + "        <small>\(t("support_band_note") | h)</small>\n"
      + "      </div>\n"
      + "    </div>\n"
      + "  </section>\n\n";
  # The support page's tip, the thank-you nav.js fills in after a tip's
  # Payment Link, and the company. Without its address the tip says "coming soon". With the
  # dialog on it opens it (data-tip-dialog), and without nav.js goes to the
  # tip's Payment Link if there is one, else stays on this page.
  def support_way($cls; $title; $text; $href; $btn):
    "      <div class=\"sway \($cls)\">\n"
    + "        <h2>\($title | h)</h2>\n"
    + "        <p>\($text)</p>\n"
    + (if $TIPS_ON then
         "        <a class=\"btn primary\" href=\"\(if $href == "" then "/support/" else $href end | h)\" rel=\"nofollow noopener\" data-tip-dialog data-support=\"tip\">\($btn | h)</a>\n"
       elif $href == "" then
         "        <span class=\"btn primary is-off\" aria-disabled=\"true\">\(t("support_soon") | h)</span>\n"
       else
         "        <a class=\"btn primary\" href=\"\($href | h)\" rel=\"nofollow noopener\" data-support=\"tip\">\($btn | h)</a>\n"
       end)
    + "      </div>\n";
  # The support page's own parts (templates/support.html), in the reader's
  # language: the tip as one big card, what makes it safe, the thank-you
  # for an old receipt; then two short questions. The rules - the legal
  # text, in Swedish or English - are the payment terms (/payments/).
  def support_ways:
    def check: "<svg viewBox=\"0 0 24 24\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M5 12.5l4.2 4.2L19 7\"/></svg>";
    "      <div class=\"support-ways is-one\">\n"
    + support_way("sway-tip"; t("support_tip_h"); t("support_tip_p") | h
                  | gsub("%AMOUNT%"; "<bdi class=\"sway-hint\">\($TIP_HINT | h)</bdi>");
                  $TIP_URL; t("support_tip_btn"))
    + "      </div>\n"
    + "      <ul class=\"sp-trust\">\n"
    + ([["support_trust_stripe", "support_trust_refund"][]
       | "        <li>\(check)\(t(.) | h)</li>\n"] | add)
    # The rules behind those, a page of the legal set (/payments/).
    + "        <li class=\"sp-trust-terms\"><svg viewBox=\"0 0 24 24\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M7 3h7l5 5v13H7zM14 3v5h5M10 13h6M10 17h4\"/></svg><a href=\"/payments/\">\(t("foot_payments") | h)</a></li>\n"
    + "      </ul>\n"
    + "      <div id=\"support-thanks\" class=\"support-thanks\" hidden"
    + " data-thanks=\"\(t("support_thanks") | h)\""
    + "></div>\n";
  # The app's own pictures (tools/site_screenshots.py in its repository):
  # public/screenshots/<lang>/<name>.webp, in the reader's language or else
  # English; $screenshots lists what is there as "<lang>/<name>". A smaller
  # copy of a picture, "<name>-<width>", is offered beside it for phones.
  def pic_lang($name):
    if ($screenshots | index("\($lang)/\($name)")) then $lang
    elif ($screenshots | index("en/\($name)")) then "en"
    else null end;
  # The pictures' own version (sync-releases.sh: their names and sizes),
  # else the release's - a picture replaced gets a new address at once.
  def pics_v($version): ($ARGS.named.pics_v // "") as $p
    | if $p != "" then $p else $version end;
  def pic_src($l; $name; $version):
    "/screenshots/\($l)/\($name).webp?v=\(pics_v($version))";
  def pic_set($l; $name; $small; $full; $version):
    if ($screenshots | index("\($l)/\($name)-\($small)")) then
      "\(pic_src($l; "\($name)-\($small)"; $version)) \($small)w, \(pic_src($l; $name; $version)) \($full)w"
    else "" end;
  # One of the app's pictures as an <img>, in the reader's language (else
  # English), with its smaller copy where there is one. Nothing where the
  # picture is missing in both.
  def pic_img($name; $small; $full; $height; $alt; $sizes; $more):
    ($R.version // "0.7.0" | tostring) as $version_any
    | pic_lang($name) as $l
    | if $l == null then "" else
        pic_set($l; $name; $small; $full; $version_any) as $set
        | "<img src=\"\(pic_src($l; $name; $version_any) | h)\""
          + (if $set != "" then " srcset=\"\($set | h)\" sizes=\"\($sizes)\"" else "" end)
          + " width=\"\($full)\" height=\"\($height)\" alt=\"\($alt | h)\"\($more)>"
      end;
  # The first picture: the app as it looks, a view at a time - live TV, the
  # guide, multiview, films and music - picked by the tabs under it. The
  # tabs are radio buttons, so they work without script and the arrow keys
  # move between them; a picture is fetched once its tab is picked.
  def views:
    [["live", "hero-1", 1280, 2560, 1600, t("hv_live"), t("hv_live_alt"),
      "<rect x=\"3\" y=\"5\" width=\"18\" height=\"12\" rx=\"2.2\"/><path d=\"M8.5 20.5h7\"/>"],
     ["guide", "feat-c3", 960, 1600, 1000, t("hv_guide"), t("hv_guide_alt"),
      "<rect x=\"3.5\" y=\"4.5\" width=\"17\" height=\"15\" rx=\"2.5\"/><path d=\"M3.5 9.5h17M3.5 14.5h17M9.5 9.5v10\"/>"],
     ["mv", "feat-mv", 960, 1600, 1000, t("feat_mv_h"), t("hv_mv_alt"),
      "<rect x=\"3.5\" y=\"3.5\" width=\"7.5\" height=\"7.5\" rx=\"2\"/><rect x=\"13\" y=\"3.5\" width=\"7.5\" height=\"7.5\" rx=\"2\"/><rect x=\"3.5\" y=\"13\" width=\"7.5\" height=\"7.5\" rx=\"2\"/><rect x=\"13\" y=\"13\" width=\"7.5\" height=\"7.5\" rx=\"2\"/>"],
     ["films", "feat-lf", 960, 1600, 1000, t("hv_films"), t("hv_films_alt"),
      "<rect x=\"4\" y=\"3.5\" width=\"16\" height=\"17\" rx=\"2.2\"/><path d=\"M8 3.5v17M16 3.5v17M4 8h4M4 12h4M4 16h4M16 8h4M16 12h4M16 16h4\"/>"],
     ["music", "feat-music", 960, 1600, 1000, t("fl_music_h"), t("hv_music_alt"),
      "<path d=\"M9 17V5l11-2v12\"/><ellipse cx=\"6.5\" cy=\"17.5\" rx=\"2.5\" ry=\"2.2\"/><ellipse cx=\"17.5\" cy=\"15.5\" rx=\"2.5\" ry=\"2.2\"/>"]]
    | map(select(pic_lang(.[1]) != null)) as $V
    | if ($V | length) == 0 then "" else
        "      <div class=\"views\" role=\"radiogroup\" aria-label=\"\(t("hv_label") | h)\" data-close=\"\(t("lb_close") | h)\">\n"
        + ([$V | to_entries[] | .key as $i | .value as [$k, $name, $s, $f, $hh, $label, $alt, $icon]
            | "        <input type=\"radio\" name=\"hv\" id=\"hv-\($k)\" class=\"hv-in hv-in-\($k)\"\(if $i == 0 then " checked" else "" end) aria-label=\"\($label | h)\">\n"] | add)
        + "        <div class=\"views-frame\">\n"
        + ([$V | to_entries[] | .key as $i | .value as [$k, $name, $s, $f, $hh, $label, $alt, $icon]
            | "          " + pic_img($name; $s; $f; $hh; $alt; "(max-width: 1100px) 94vw, 760px";
                " class=\"hv hv-\($k)\" decoding=\"async\""
                + (if $i == 0 then " fetchpriority=\"high\"" else " loading=\"lazy\"" end)) + "\n"] | add)
        + "        </div>\n"
        + "        <div class=\"views-tabs\" aria-hidden=\"true\">"
        + ([$V[] | . as [$k, $name, $s, $f, $hh, $label, $alt, $icon]
            | "<label for=\"hv-\($k)\" class=\"hv-tab hv-tab-\($k)\"><svg viewBox=\"0 0 24 24\" focusable=\"false\">\($icon)</svg><span>\($label | h)</span></label>"] | add)
        + "</div>\n"
        + "      </div>\n" end;
  # The home server's pictures: the app on the computer, and the iPhone app
  # beside it - in the reader's theme, as the Apple page shows it.
  def srv_stage:
    pic_img("srv"; 1280; 2560; 1600; t("srv_pc_alt"); "(max-width: 1100px) 94vw, 980px";
            " class=\"srv-pc\" loading=\"lazy\" decoding=\"async\"") as $pc
    | (($ARGS.named.pics_v // "") | if test("^[A-Za-z0-9]{1,32}$") then "?v=" + . else "" end) as $q
    | "/apple/shots/iphone-home-dark.webp\($q)" as $dark
    | "/apple/shots/iphone-home-light.webp\($q)" as $light
    | if $pc == "" then "" else
        "      <div class=\"srv-stage\">\n"
        + "        \($pc)\n"
        + "        <picture class=\"srv-phone\"><source srcset=\"\($dark | h)\" media=\"(prefers-color-scheme: dark)\">"
        + "<img src=\"\($light | h)\" width=\"390\" height=\"844\" alt=\"\(t("srv_phone_alt") | h)\" loading=\"lazy\" decoding=\"async\"></picture>\n"
        + "      </div>\n" end;
  # TV mode with the phone remote beside it: the app's own picture, in the
  # reader's language.
  def tvm_pic:
    pic_img("feat-tv"; 960; 1600; 1000; t("feat_tv_h") | gsub("&amp;"; "&"); "(max-width: 860px) 94vw, 700px";
            " loading=\"lazy\" decoding=\"async\"") as $img
    | if $img == "" then "" else "      <div class=\"split-pic\">\($img)</div>\n" end;
  def music_pic:
    pic_img("feat-music"; 960; 1600; 1000; t("hv_music_alt"); "(max-width: 860px) 94vw, 700px";
            " loading=\"lazy\" decoding=\"async\"") as $img
    | if $img == "" then "" else "      <div class=\"split-pic\">\($img)</div>\n" end;
  # Three things it does, each a drawing and a line, on to its row in the
  # full list (/features/) - no picture of the app: the page has those above.
  def tiles:
    {c1: "<rect class=\"off\" x=\"40\" y=\"116\" width=\"240\" height=\"10\" rx=\"5\"/><rect class=\"on\" x=\"40\" y=\"116\" width=\"120\" height=\"10\" rx=\"5\"/><circle class=\"knob\" cx=\"160\" cy=\"121\" r=\"13\"/><path class=\"ln\" d=\"M137 44a28 28 0 1 1-5 24M134 26v19h19\"/>",
     mv: "<rect class=\"off\" x=\"64\" y=\"25\" width=\"60\" height=\"36\" rx=\"7\"/><rect class=\"on\" x=\"130\" y=\"25\" width=\"60\" height=\"36\" rx=\"7\"/><rect class=\"off\" x=\"196\" y=\"25\" width=\"60\" height=\"36\" rx=\"7\"/><rect class=\"off\" x=\"64\" y=\"67\" width=\"60\" height=\"36\" rx=\"7\"/><rect class=\"off\" x=\"130\" y=\"67\" width=\"60\" height=\"36\" rx=\"7\"/><rect class=\"off\" x=\"196\" y=\"67\" width=\"60\" height=\"36\" rx=\"7\"/><rect class=\"off\" x=\"64\" y=\"109\" width=\"60\" height=\"36\" rx=\"7\"/><rect class=\"off\" x=\"130\" y=\"109\" width=\"60\" height=\"36\" rx=\"7\"/><rect class=\"off\" x=\"196\" y=\"109\" width=\"60\" height=\"36\" rx=\"7\"/>",
     c4: "<circle class=\"ring\" cx=\"160\" cy=\"85\" r=\"50\"/><circle class=\"rec\" cx=\"160\" cy=\"85\" r=\"31\"/>"} as $art
    | "      <div class=\"tls\">\n"
    + ([[["c1", "rewind"], ["mv", "mv"], ["c4", "rec"]][] | . as [$k, $f]
        | "        <a class=\"tl\" href=\"/features/#f-\($f)\">"
          + "<svg class=\"tl-art\" viewBox=\"0 0 320 170\" aria-hidden=\"true\" focusable=\"false\">\($art[$k])</svg>"
          + "<span class=\"tl-text\"><h3>\(t("feat_\($k)_h"))</h3><p>\(t("feat_\($k)_s") | h)</p></span></a>\n"] | add)
    + "      </div>\n";
  # json_encode(..., JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE), which
  # still writes U+2028 and U+2029 escaped - and <, > and & escaped as
  # JSON_HEX_TAG | JSON_HEX_AMP do: it sits in a <script> element, which a
  # "</script>" in a release's tag or a translation would otherwise end.
  def php_json: tojson | gsub(" "; "\\u2028") | gsub(" "; "\\u2029")
    | gsub("<"; "\\u003c") | gsub(">"; "\\u003e") | gsub("&"; "\\u0026");
  def jsonld($version):
    ({"@type": "SoftwareApplication", "@id": "\($SITE)/#app", "name": "dopeIPTV",
      "alternateName": "dopeiptv",
      "operatingSystem": "Linux, macOS, Windows",
      "applicationCategory": "MultimediaApplication",
      "applicationSubCategory": "IPTV player", "description": t("meta_desc"),
      "softwareVersion": $version, "url": "\($SITE)/",
      "downloadUrl": "\($SITE)/#download", "installUrl": "\($SITE)/#download",
      "featureList": ["Xtream Codes, M3U and Stalker portals", "Enigma2, Tvheadend, Jellyfin, Emby and Plex",
        "Full XMLTV EPG guide", "Live timeshift and catch-up TV", "One-click recording",
        "Multiview — up to nine channels at once", "A player of its own, dopeplayer",
        "Home: continue watching, favourites and a watch-later list",
        "Every source: all your sources' channels in one list",
        "Downloads to watch offline",
        "TV mode with a remote, a game controller or the phone",
        "Casting to Chromecast, DLNA smart TVs, Kodi and Apple TV", "Subtitles from OpenSubtitles",
        "Desktop media controls and media keys", "One search across every source",
        "New-episode alerts for followed series", "Trakt and Simkl sync",
        "Your own local video and music files",
        "Home TV server: phones, computers and the iPhone, iPad and Apple TV app watch through it",
        "An HDHomeRun tuner for Plex, Jellyfin and Emby",
        "An Xtream Codes login for other IPTV apps",
        "Watching away from home, with WireGuard built in",
        "Runs without a window on a NAS or a Raspberry Pi"],
      "license": "\($REPO)/blob/main/LICENSE", "isAccessibleForFree": true,
      "author": {"@id": "\($SITE)/#org"}, "publisher": {"@id": "\($SITE)/#org"},
      "sameAs": [$REPO, "https://www.wikidata.org/wiki/Q142109783"],
      "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"}}
     + (if ($screenshots | index("en/hero-1")) then {"screenshot": "\($SITE)/screenshots/en/hero-1.webp"}
        elif ($screenshots | index("en/main")) then {"screenshot": "\($SITE)/screenshots/en/main.webp"} else {} end)) as $app
    | {"@context": "https://schema.org",
       "@graph": [
         {"@type": "Organization", "@id": "\($SITE)/#org", "name": "dopeIPTV",
          "url": "\($SITE)/", "logo": "\($SITE)/favicon.png", "sameAs": [$REPO],
          "parentOrganization": {"@type": "Organization", "name": "Solecraft AB",
                                 "url": "https://solecraft.se/"}},
         {"@type": "WebSite", "@id": "\($SITE)/#website", "name": "dopeIPTV",
          "url": "\($SITE)/", "inLanguage": $lang,
          "publisher": {"@id": "\($SITE)/#org"}},
         $app]}
    | php_json;
  def page_index:
    ($R.version // "0.7.0" | tostring) as $version
    | (if ($R.published_at | truthy) then fmt_date($R.published_at | tostring) else "" end) as $reldate
    | (($R.notes // "") | tostring | render_notes) as $notes
    | $tpl
    | expand(common + {version: ($version | h), canonical: (url("/"; $lang) | h)};
        ({hreflang: hreflang("/"), jsonld: jsonld($version), nav: nav("home"),
         views: views, srv_stage: srv_stage, music_pic: music_pic, tvm_pic: tvm_pic, tiles: tiles,
         release_tag: ((if ($reldate | truthy) then " · " + ($reldate | h) else " · " + (t("dl_latest") | h) end)
           + (if $notes == "" then "" else
                " · <a class=\"wn-link\" href=\"\($REPO | h)/releases/tag/v\($version | h)\" rel=\"nofollow\" data-wn>\(t("wn_h2") | h)</a>" end)),
         downloads: downloads($version; $reldate), dl_oses: dl_oses, dl_apps: dl_apps,
         apps_sec: apps_section, reviews: reviews_section,
         support: (if $SUPPORT_ON then support_band else "" end),
         verify: (if $sums == "1" then "      <p class=\"autonote\">\(t("note_verify"))</p>\n" else "" end),
         # What's new: the notes in a <template>, opened in a dialog from the
         # link beside the version (app.js) - no section of their own.
         whatsnew: (if $notes == "" then "" else
           "  <template id=\"wn-notes\" data-title=\"\(t("wn_h2") | h) · v\($version | h)\""
           + " data-more=\"\(t("wn_full") | h)\" data-close=\"\(t("lb_close") | h)\">\($notes)</template>\n" end)}));

# -- help/index.php --------------------------------------------------------------

  # Every language of the site, each in its own name - the answer to "which
  # languages?" lists them all ("%LANGS%" in its text), in i18n.json's order.
  # "%SUPPORT%" in an answer is the link to the support page.
  def langlist:
    "<ul class=\"langlist\">"
    + ([$S.names | to_entries[] | select(.key as $k | $avail | index($k) != null)
        | "<li lang=\"\(.key | h)\"><bdi>\(.value | h)</bdi></li>"] | join(""))
    + "</ul>";
  # The help page (site/help.json): its topics in "groups" - each with its
  # icon, its title's key and the answers in it by id ("watch-rewind" is
  # help_watch_rewind_q / _a, so an answer keeps its id, and every link to
  # it, whichever topic it is filed under) -, the questions asked most in
  # "popular", the three steps to begin with in "steps", and an answer's
  # neighbours in "related". A topic of the features page links there.
  def hkey($id): "help_" + ($id | sub("-"; "_"));
  def hq($id): t(hkey($id) + "_q") as $q | if $q == hkey($id) + "_q" then null else $q end;
  def page_help:
    ($R.version // "" | tostring) as $version
    | "<svg class=\"ic\" viewBox=\"0 0 24 24\" aria-hidden=\"true\" focusable=\"false\">" as $svg
    | ($HELP.related // {}) as $REL
    | [$HELP.groups[] | . as $g | {k, title, features, icon,
        items: [.items[] | select(hq(.) != null)]} | select(.items | length > 0)] as $GROUPS
    | $tpl
    | expand(common + {canonical: (url("/help/"; $lang) | h)};
        {hreflang: hreflang("/help/"), nav: nav("help"),
         popular: ([($HELP.popular // [])[] | select(hq(.) != null)
           | "              <li><a href=\"#\(. | h)\">\(hq(.) | h)</a></li>\n"] | add // ""),
         steps: ([($HELP.steps // [])[] | . as $st
           | ($st.links // []) as $links
           | "            <li class=\"help-step\">"
             + (if $st.href then "<a class=\"help-step-a\" href=\"#\($st.href | h)\">" else "<div class=\"help-step-a\">" end)
             + "<h3>\(t("help_step_\($st.k)_h") | h)</h3><p>\(t("help_step_\($st.k)_p") | h)</p>"
             + (if ($links | length) > 0 then
                  "<span class=\"help-step-os\">" + ([$links[] | "<a href=\"#\(.[1] | h)\">\(.[0] | h)</a>"] | join("")) + "</span>"
                else "" end)
             + (if $st.href then "</a>" else "</div>" end)
             + "</li>\n"] | add // ""),
         toc: ([$GROUPS[]
           | "          <a href=\"#\(.k | h)\" data-toc=\"\(.k | h)\">\($svg)\(.icon)</svg><span class=\"l\">\(t(.title) | h)</span><span class=\"n\">\(.items | length)</span></a>\n"] | add // ""),
         topic_options: ([$GROUPS[]
           | "            <option value=\"\(.k | h)\">\(t(.title) | h)</option>\n"] | add // ""),
         sections: ([$GROUPS[] | . as $g
           | "          <section class=\"help-sec\" id=\"\($g.k | h)\" data-sec=\"\($g.k | h)\" aria-labelledby=\"\($g.k | h)-h\">\n"
             + "            <h2 id=\"\($g.k | h)-h\">\($svg)\($g.icon)</svg>\(t($g.title) | h)</h2>\n"
             + (t("help_g_\($g.k)_p") as $p | if $p != "help_g_\($g.k)_p" then "            <p class=\"help-sec-p\">\($p | h)</p>\n" else "" end)
             + ([$g.items[] as $id
                 | hq($id) as $q
                 | "            <details class=\"help-item\" id=\"\($id | h)\">\n"
                   + "              <summary><span class=\"help-q\"><span class=\"help-q-topic\">\(t($g.title) | h)</span><h3>\($q | h)</h3></span></summary>\n"
                   # The quick answer first (help_<id>_s): a sentence or two
                   # that answers at once, the steps and the details under it.
                   + "              <div class=\"help-a\">"
                   # The reader's own language's alone - never English's over
                   # an answer in another language.
                   + ($T[hkey($id) + "_s"] as $s | if ($s // "") != "" then
                        "<div class=\"help-short\"><span class=\"help-short-l\">\(t("help_short_label") | h)</span><p>\($s)</p></div>"
                      else "" end)
                   + "\(t(hkey($id) + "_a") | gsub("%LANGS%"; langlist) | gsub("%SUPPORT%"; "/support/"))"
                   # The settings page the answer is about, as the app shows
                   # it in the reader's language (tools/help_screenshots.py
                   # in the app's repository). Inside a closed <details>,
                   # so it loads when the question is opened.
                   + (if ($S.help_shots // [] | index($id)) then
                        "<img class=\"help-shot\" src=\"/help-shots/\($lang | h)/\($id | h).webp?v=\(pics_v($version) | h)\""
                        + " width=\"\($S.help_shot_size[0])\" height=\"\($S.help_shot_size[1])\""
                        + " loading=\"lazy\" decoding=\"async\" alt=\"\($q | h)\">"
                      else "" end)
                   # What the answer shows on screen, as the front page's
                   # pictures of the app show it (help.json "pictures").
                   # The whole window is small on a phone: a tap opens it
                   # at its full size.
                   + (($HELP.pictures // {})[$id] as $pic
                      | if $pic == null then "" else
                          pic_lang("feat-\($pic)") as $pl
                          | pic_img("feat-\($pic)"; 960; 1600; 1000; $q; "(max-width: 700px) 94vw, 640px";
                                    " class=\"help-shot\" loading=\"lazy\" decoding=\"async\"") as $img
                          | if $img == "" then "" else
                              "<a class=\"help-shot-link\" href=\"\(pic_src($pl; "feat-\($pic)"; ($R.version // "0.7.0" | tostring)) | h)\">\($img)</a>"
                            end
                        end)
                   + ([($REL[$id] // [])[] | select(hq(.) != null)
                       | "<a href=\"#\(. | h)\">\(hq(.) | h)</a>"] as $rel
                      | if ($rel | length) > 0 then
                          "<p class=\"help-rel\"><span>\(t("help_related") | h)</span>\($rel | join(""))</p>"
                        else "" end)
                   + "</div>\n"
                   + "            </details>\n"] | add // "")
             + (if ($g.features // "") != "" then
                  "            <a class=\"help-sec-more\" href=\"/features/#\($g.features | h)\">\(t("help_features_link") | h)</a>\n"
                else "" end)
             + "          </section>\n"] | add // "")});

# -- /features/ -------------------------------------------------------------------
# Everything the app does, a line each: site/features.json lists the groups
# (an icon each) and their features in order, with the help answer a feature
# links to; the words are fl_g_<group>, fl_<key>_h and fl_<key>_p. Read as
# --slurpfile featfile, and absent (an older sync) as an empty list.

  def page_features:
    ($R.version // "" | tostring) as $version
    | ($ARGS.named.featfile[0] // {groups: []}) as $FL
    | ([$FL.groups[].items | length] | add // 0) as $total
    | "<svg class=\"ic\" viewBox=\"0 0 24 24\" aria-hidden=\"true\" focusable=\"false\">" as $svg
    | $tpl
    | expand(common + {canonical: (url("/features/"; $lang) | h)};
        {hreflang: hreflang("/features/"), nav: nav("features"),
         fl_index: ("          <a href=\"#top\" data-g=\"\" aria-current=\"true\">\(t("fl_all") | h)<span class=\"n\">\($total)</span></a>\n"
           + ([$FL.groups[]
               | "          <a href=\"#\(.k | h)\" data-g=\"\(.k | h)\">\($svg)\(.icon)</svg><span class=\"l\">\(t("fl_g_\(.k)") | h)</span><span class=\"n\">\(.items | length)</span></a>\n"]
              | add // "")),
         fl_groups: ([$FL.groups[] | .k as $g
           | "          <section class=\"fl-group\" id=\"\($g | h)\" data-g=\"\($g | h)\" aria-labelledby=\"\($g | h)-h\">\n"
             + "            <h2 id=\"\($g | h)-h\">\($svg)\(.icon)</svg>\(t("fl_g_\($g)") | h)</h2>\n"
             + "            <ul class=\"fl-list\">\n"
             + ([.items[] | . as [$k, $help]
                 | "              <li class=\"fl-item\" id=\"f-\($k | h)\"><h3>\(t("fl_\($k)_h") | h)</h3><p>\(t("fl_\($k)_p") | h)</p>"
                   + (if $help != "" then
                        "<a class=\"fl-help\" href=\"/help/#\($help | h)\">\(t("fl_help") | h)</a>"
                      else "" end)
                   + "</li>\n"] | add // "")
             + "            </ul>\n"
             + "          </section>\n"] | add // "")});

# -- /server/: the home server --------------------------------------------------
# What dopeIPTV is as the home's TV server, for whoever searches for one: the
# computer with our own apps, made for it and each with its way there, three
# steps, what else it does (media servers, other apps, away, without a
# screen), the common questions (also as FAQPage structured data). Its words are sp_*
# in site/lang/. It names no other IPTV player - "other IPTV apps" - only the
# media servers it is a tuner for.

  # An app's picture, one file per theme ("" where it has one look alone).
  def srvp_shot($light; $dark; $cls; $w; $ht; $alt; $more):
    (($ARGS.named.pics_v // "") | if test("^[A-Za-z0-9]{1,32}$") then "?v=" + . else "" end) as $q
    | "<picture class=\"\($cls)\">"
      + (if $dark == "" then "" else "<source srcset=\"\($dark + $q | h)\" media=\"(prefers-color-scheme: dark)\">" end)
      + "<img src=\"\($light + $q | h)\" width=\"\($w)\" height=\"\($ht)\" alt=\"\($alt | h)\"\($more) decoding=\"async\"></picture>";
  # The way to each app: its store once it is there, else its page here.
  def srvp_apple_href: if $APPLE_STORE != "" then [$APPLE_STORE, " rel=\"noopener\""] else ["/apple/", ""] end;
  def srvp_play_href: if $PLAY_STORE != "" then [$PLAY_STORE, " rel=\"noopener\""] else ["/android/", ""] end;
  def srvp_ways:
    # "Android (beta)": the beta word as the reader's own language writes it.
    (if $PLAY_STORE != "" then "" else ($T.android_go // $E.android_go // "" | capture("\\[beta\\](?<b>.*?)\\[/beta\\]").b) // "" end) as $beta
    | srvp_apple_href as [$a, $ar] | srvp_play_href as [$g, $gr]
    | "<a class=\"btn ghost\" href=\"\($a | h)\"\($ar)>\((if $APPLE_STORE != "" then t("apple_store_btn") else t("apple_short") end) | h)</a>"
      + "<a class=\"btn ghost\" href=\"\($g | h)\"\($gr)>\("Android" + $beta | h)</a>";
  # The computer with a phone of each kind before its corners, each named.
  def srvp_stage:
    pic_img("hero-1"; 1280; 2560; 1600; t("hv_live_alt"); "(max-width: 1100px) 92vw, 870px";
            " class=\"srvp-pc\" decoding=\"async\"") as $pc
    | if $pc == "" then "" else
        "      <div class=\"srvp-stage\">\n        \($pc)\n        "
        + srvp_shot("/android/shots/phone-live-light.webp"; "/android/shots/phone-live-dark.webp"; "srvp-ph srvp-ph-a"; 660; 1467;
                    (t("apple_alt_channels") | gsub("%DEVICE%"; "Android")); "")
        + "\n        "
        + srvp_shot("/apple/shots/iphone-home-light.webp"; "/apple/shots/iphone-home-dark.webp"; "srvp-ph srvp-ph-i"; 660; 1434;
                    (t("apple_alt_home") | gsub("%DEVICE%"; "iPhone")); "")
        + "\n      </div>\n"
        + "      <div class=\"srvp-cap\" aria-hidden=\"true\"><span>Android</span><b>\(t("chip_server") | h)</b><span>iPhone</span></div>\n" end;
  def srvp_apps:
    def card($name; $words; $go; $btn; $tv; $mob):
      $go as [$href, $rel]
      | "        <div class=\"srvp-app\"><h3>\(t($name) | h)</h3><p>\(t($words) | h)</p>"
        + "<p class=\"srvp-go\"><a class=\"btn primary\" href=\"\($href | h)\"\($rel)>\(t($btn) | h)</a></p>"
        + "<div class=\"srvp-pics\" aria-hidden=\"true\">\($tv)\($mob)</div></div>\n";
    "      <div class=\"srvp-apps\">\n"
    + card("apple_h"; "sp_apple_p"; srvp_apple_href; (if $APPLE_STORE != "" then "apple_store_btn" else "apple_news_go" end);
           srvp_shot("/apple/shots/appletv-home-dark.webp"; ""; "srvp-tv"; 1920; 1080; ""; " loading=\"lazy\"");
           srvp_shot("/apple/shots/iphone-guide-light.webp"; "/apple/shots/iphone-guide-dark.webp"; "srvp-mob"; 660; 1434; ""; " loading=\"lazy\""))
    + card("android_h"; "android_srv_p"; srvp_play_href; (if $PLAY_STORE != "" then "android_play_btn" else "android_go" end);
           srvp_shot("/android/shots/tv-home-dark.webp"; ""; "srvp-tv"; 1920; 1080; ""; " loading=\"lazy\"");
           srvp_shot("/android/shots/phone-guide-light.webp"; "/android/shots/phone-guide-dark.webp"; "srvp-mob"; 660; 1467; ""; " loading=\"lazy\""))
    + "      </div>\n";
  def page_server:
    "/server/" as $path
    | url($path; $lang) as $u
    | $tpl
    | expand(common + {canonical: ($u | h)};
        {hreflang: hreflang($path), nav: nav("server"), ways: srvp_ways, stage: srvp_stage, apps: srvp_apps,
         nas: (t("sp_nas_p") | h | gsub("%CMD%"; "<code dir=\"ltr\">dopeiptv --server</code>")),
         jsonld: ({"@context": "https://schema.org",
                   "@graph": [
                     {"@type": "WebPage", "@id": "\($u)#page", "url": $u, "name": t("sp_meta_title"),
                      "description": t("sp_desc"), "inLanguage": $lang,
                      "isPartOf": {"@id": "\($SITE)/#website"}, "about": {"@id": "\($SITE)/#app"}},
                     {"@type": "FAQPage", "@id": "\($u)#faq", "inLanguage": $lang,
                      "mainEntity": [range(1; 7) as $i
                        | {"@type": "Question", "name": t("sp_q\($i)"),
                           "acceptedAnswer": {"@type": "Answer", "text": t("sp_a\($i)")}}]}]}
                  | php_json)});

# -- apple/index.php: dopeIPTV for iPhone, iPad and Apple TV ----------------
# The Apple app's own page, apart from the computer app's: what it is, its
# pictures, what it does, that it is private, what you need, the waiting
# list for its test, and its support. Its words are apple_* in site/lang/;
# whether it is in the App Store yet, and its pictures, site/apple.json.
# Never the computer app's features: they are two programs.

  # A picture's file, as apple.json names it: under /apple/shots/ alone, a
  # name of plain characters, an image's ending - else none.
  def apple_shot_path:
    if type == "string" and test("^/apple/shots/[A-Za-z0-9_-][A-Za-z0-9._-]{0,80}\\.(png|jpe?g|webp)$")
       and (test("\\.\\.") | not) then . else null end;
  # A picture's address with the pictures' version (sync-releases.sh: their
  # names and sizes), so one replaced under the same name is fetched anew -
  # nginx lets browsers keep a .webp a week.
  def apple_shot_v:
    if . == null then null
    else ($ARGS.named.pics_v // "") as $v
      | if ($v | type) == "string" and ($v | test("^[A-Za-z0-9]{1,32}$")) then "\(.)?v=\($v)" else . end
    end;
  # Its pictures per device (apple.json shots: Apple TV 16:9, iPad and
  # iPhone as they are held), each a link to the file - full size without
  # script, over the page with it (nav.js) - in the reader's theme, light
  # or dark. A device with none yet shows empty frames of its shape.
  def apple_gallery:
    ($APPLE.shots // {} | if type == "object" then . else {} end) as $SH
    | ($APPLE.slots // 3 | if type == "number" and . >= 1 and . <= 6 then floor else 3 end) as $SLOTS
    | [[["tv", "Apple TV", "tv", "apple_tv_p"], ["ipad", "iPad", "tablet", "apple_ipad_p"], ["iphone", "iPhone", "phone", "apple_iphone_p"]][]
       | . as [$k, $name, $icon, $where]
       | {k: $k, name: $name, icon: $icon, where: $where,
          shots: [($SH[$k] // [] | if type == "array" then . else [] end)[]
                  | select(type == "object")
                  | {light: (.light | apple_shot_path), dark: (.dark | apple_shot_path),
                     alt: (.alt // "" | if type == "string" then . else "" end)}
                  | select(.light != null)]}] as $groups
    | ([$groups[].shots | length] | add) as $total
    | (if $total == 0 then "      <p class=\"ap-shots-soon\">\(t("apple_shots_soon") | h)</p>\n" else "" end)
      + ([$groups[] as $g
          | "      <div class=\"ap-group ap-group-\($g.k)\">\n"
            + "        <h3 class=\"ap-group-h\">\($g.name) <span>\(t($g.where) | h)</span></h3>\n"
            + "        <ul class=\"ap-row\">\n"
            + (if ($g.shots | length) == 0 then
                 [range($SLOTS) | "          <li class=\"ap-slot\" aria-hidden=\"true\"><span class=\"ap-frame\">\(apple_svg($g.icon; "ap-slot-ic"))</span></li>\n"] | add
               else
                 [$g.shots | to_entries[] | .key as $i | .value as $s
                  | (if $s.alt != "" then t($s.alt) else t("apple_shot_alt") end
                     | gsub("%DEVICE%"; $g.name) | gsub("%N%"; fmt_count($i + 1)) | h) as $alt
                  | ($s.light | apple_shot_v) as $light | ($s.dark | apple_shot_v) as $dark
                  | "          <li><a class=\"ap-shot\" href=\"\($light | h)\"><span class=\"ap-frame\"><picture>"
                    + (if $dark != null then "<source srcset=\"\($dark | h)\" media=\"(prefers-color-scheme: dark)\">" else "" end)
                    + "<img src=\"\($light | h)\" alt=\"\($alt)\" loading=\"lazy\" decoding=\"async\"></picture></span></a></li>\n"] | add
               end)
            + "        </ul>\n"
            + "      </div>\n"] | add);
  # The app on its three screens under the headline: an Apple TV with an iPad
  # and an iPhone before it, cut off by the band's foot. The dark pictures in
  # both themes: the band is dark in both.
  def apple_stage:
    def pic($dev; $cls; $name; $alt; $w; $hh):
      "        <span class=\"ap-st \($cls)\"><img src=\"\("/apple/shots/\($name)-dark.webp" | apple_shot_v)\" width=\"\($w)\" height=\"\($hh)\" alt=\"\(t($alt) | gsub("%DEVICE%"; $dev) | h)\" decoding=\"async\"></span>\n";
    "      <div class=\"wrap ap-stage\">\n"
    + pic("Apple TV"; "ap-st-tv"; "appletv-home"; "apple_alt_home"; 1920; 1080)
    + pic("iPad"; "ap-st-ipad"; "ipad-guide"; "apple_alt_guide"; 1376; 1032)
    + pic("iPhone"; "ap-st-phone"; "iphone-player"; "apple_alt_player"; 660; 1428)
    + "      </div>\n";
  # What it does: a card each, with its name in everyday words, a sentence
  # and an icon drawn as the menu's are (README, "One look everywhere").
  def apple_does_icons:
    {live: apple_icon("tv"),
     guide: "<rect x=\"3\" y=\"4\" width=\"18\" height=\"16\" rx=\"2.4\"/><path d=\"M3 9.5h18M8.5 9.5V20M14.5 9.5V20\"/>",
     library: "<rect x=\"3\" y=\"4\" width=\"18\" height=\"16\" rx=\"2.4\"/><path d=\"M7.5 4v16M16.5 4v16M3 9h4.5M3 15h4.5M16.5 9H21M16.5 15H21\"/>",
     catchup: "<path d=\"M4.2 13A8 8 0 1 0 6.6 6.3\"/><path d=\"M4 3.8v4.4h4.4\"/><path d=\"M12 8.5V12l2.6 1.8\"/>",
     home: "<path d=\"M3.5 11 12 4l8.5 7\"/><path d=\"M5.8 9.4V20h12.4V9.4\"/><path d=\"M10 20v-5.2h4V20\"/>",
     music: "<path d=\"M9 17.5V6.2l10.5-2.2v11.3\"/><circle cx=\"6.6\" cy=\"17.5\" r=\"2.4\"/><circle cx=\"17.1\" cy=\"15.3\" r=\"2.4\"/>",
     icloud: "<path d=\"M7.2 18.5h9.6a4.1 4.1 0 0 0 .5-8.2 5.6 5.6 0 0 0-10.7 1.4 3.4 3.4 0 0 0 .6 6.8z\"/>",
     favs: "<path d=\"M12 20s-7.6-4.5-7.6-10.1A4.3 4.3 0 0 1 12 7.2a4.3 4.3 0 0 1 7.6 2.7C19.6 15.5 12 20 12 20z\"/>",
     search: "<circle cx=\"11\" cy=\"11\" r=\"6.5\"/><path d=\"m16 16 4.5 4.5\"/>",
     providers: "<rect x=\"4\" y=\"4\" width=\"16\" height=\"6.5\" rx=\"1.8\"/><rect x=\"4\" y=\"13.5\" width=\"16\" height=\"6.5\" rx=\"1.8\"/><path d=\"M8 7.25h.01M8 16.75h.01\"/>",
     langs: "<circle cx=\"12\" cy=\"12\" r=\"8.5\"/><path d=\"M3.5 12h17M12 3.5c2.4 2.5 3.5 5.4 3.5 8.5s-1.1 6-3.5 8.5c-2.4-2.5-3.5-5.4-3.5-8.5S9.6 6 12 3.5z\"/>"};
  def apple_does:
    apple_does_icons as $IC
    | "      <ul class=\"ap-does-list\">\n"
      + ([["live", "guide", "library", "catchup", "icloud", "home", "music", "search", "providers", "langs"][]
          | "        <li><span class=\"ap-ic\" aria-hidden=\"true\"><svg viewBox=\"0 0 24 24\" focusable=\"false\">\($IC[.])</svg></span><h3>\(t("apple_does_" + (if . == "icloud" then "favs" else . end) + "_h") | h)</h3><p>\(t("apple_does_" + .) | h)</p></li>\n"]
         | add)
      + "      </ul>\n";
  # Private, and what you need: two short cards side by side.
  def app_facts($private; $more; $need):
    "      <div class=\"ap-facts\">\n"
    + "        <section class=\"ap-fact\" aria-labelledby=\"ap-private-h\">\n"
    + "          <span class=\"ap-ic\" aria-hidden=\"true\"><svg viewBox=\"0 0 24 24\" focusable=\"false\"><rect x=\"5\" y=\"10.5\" width=\"14\" height=\"10\" rx=\"2.2\"/><path d=\"M8.5 10.5V8a3.5 3.5 0 0 1 7 0v2.5\"/></svg></span>\n"
    + "          <h2 id=\"ap-private-h\">\(t("apple_private_h") | h)</h2>\n"
    + "          <p>\($private | h)</p>\n"
    + $more
    + "        </section>\n"
    + "        <section class=\"ap-fact\" aria-labelledby=\"ap-need-h\">\n"
    + "          <span class=\"ap-ic\" aria-hidden=\"true\"><svg viewBox=\"0 0 24 24\" focusable=\"false\"><circle cx=\"12\" cy=\"12\" r=\"8.5\"/><path d=\"M12 11v5.5M12 7.6h.01\"/></svg></span>\n"
    + "          <h2 id=\"ap-need-h\">\(t("apple_need_h") | h)</h2>\n"
    + "          <p>\(t("apple_need_p") | h)\($need)</p>\n"
    + "        </section>\n"
    + "      </div>\n";
  def apple_facts:
    app_facts(t("apple_private_p");
      "          <p class=\"ap-fact-more\"><a href=\"/apple/privacy/\">\(t("apple_privacy_link") | h)</a></p>\n"; "");
  # At the page's end: the app's support and its privacy policy - the
  # addresses App Store Connect is given - and the computer app, one line.
  def apple_links:
    def card($href; $label; $icon):
      "          <a class=\"ap-link\" href=\"\($href)\"><span class=\"ap-ic\" aria-hidden=\"true\"><svg viewBox=\"0 0 24 24\" focusable=\"false\">\($icon)</svg></span><span class=\"ap-link-t\">\($label | h)</span><svg class=\"ap-link-arr\" viewBox=\"0 0 24 24\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M5 12h13M13 7l5 5-5 5\"/></svg></a>\n";
    "      <nav class=\"ap-links\" aria-label=\"\(t("apple_short") | h)\">\n"
    + card("/apple/support/"; t("apple_support_link");
        "<circle cx=\"12\" cy=\"12\" r=\"8.5\"/><path d=\"M9.6 9.4a2.5 2.5 0 0 1 4.8.9c0 1.7-2.4 2.2-2.4 3.7M12 17.2h.01\"/>")
    + card("/apple/privacy/"; t("apple_privacy_link");
        "<path d=\"M12 3.5 5 6.2v5.3c0 4.2 2.9 7.6 7 9 4.1-1.4 7-4.8 7-9V6.2z\"/><path d=\"m9.2 12.2 2 2 3.8-4\"/>")
    + "      </nav>\n"
    + "      <p class=\"ap-computer\">\(t("apple_computer_q") | h) <a href=\"/#download\">\(t("apple_computer_a") | h)</a></p>\n";
  # The waiting list for the test (TestFlight), while the app is not in
  # the App Store: a form that works without JavaScript, posted to the
  # service (donate/waitlist.py), which answers with this same page - the
  # form again with what was typed and each error beside its field, or
  # what happened in its place. It finds the form between <!--wl--> and
  # <!--/wl--> and fills in the value="" of the address, the checked of a
  # device and the two error lines by their exact words: change them here
  # and there together (donate/test_waitlist.py holds both). Once the app
  # is in the store the way there closes the page, and no form.
  def apple_device($value; $icon; $name):
    "            <label><input type=\"checkbox\" name=\"device\" value=\"\($value)\">\(apple_svg($icon; ""))<b>\($name)</b><i aria-hidden=\"true\"></i></label>\n";
  def waitlist_form($app; $head; $sub; $fine; $devices):
    "      <!--wl--><div class=\"wl\" id=\"waitlist\">\n"
    + "        <h2 class=\"wl-h\">\($head | h)</h2>\n"
    + "        <p class=\"wl-sub\">\($sub | h)</p>\n"
    + "        <form class=\"wl-form\" method=\"post\" action=\"/\($app)/waitlist#waitlist\" accept-charset=\"utf-8\">\n"
    + "          <input type=\"hidden\" name=\"lang\" value=\"\($lang | h)\">\n"
    + "          <fieldset aria-describedby=\"wl-err-dev\"><legend>\(t("wl_legend") | h)</legend>\n"
    + "          <div class=\"wl-dev\">\n"
    + $devices
    + "          </div></fieldset>\n"
    + "          <p class=\"wl-err\" id=\"wl-err-dev\" hidden></p>\n"
    # A robot fills in every field; a person never sees this one.
    + "          <div class=\"wl-hp\" aria-hidden=\"true\"><label>\(t("wl_hp") | h) <input type=\"text\" name=\"hp\" value=\"\" tabindex=\"-1\" autocomplete=\"off\"></label></div>\n"
    + "          <div class=\"wl-row\"><input id=\"wl-email\" name=\"email\" type=\"email\" required maxlength=\"254\" autocomplete=\"email\" inputmode=\"email\" spellcheck=\"false\" autocapitalize=\"off\" placeholder=\"\(t("wl_email") | h)\" aria-label=\"\(t("wl_email") | h)\" aria-describedby=\"wl-err-email\" value=\"\"><button class=\"btn primary\" type=\"submit\">\(t("wl_join") | h)</button></div>\n"
    + "          <p class=\"wl-err\" id=\"wl-err-email\" hidden></p>\n"
    + "        </form>\n"
    + "        <p class=\"wl-fine\">\($fine | h) <a href=\"/privacy/#\(if $lang == "sv" then "vantelistan" else "waitlist" end)\">\(t("wl_privacy") | h)</a></p>\n"
    + "      </div><!--/wl-->\n";
  def apple_waitlist:
    if $APPLE_STORE != "" then
      "      <div class=\"ap-end\">\n"
      + "        <h2 id=\"ap-end-h\">\(t("apple_sec_h") | h)</h2>\n"
      + "        <a class=\"btn primary\" href=\"\($APPLE_STORE | h)\" rel=\"noopener\">\(t("apple_store_btn") | h)</a>\n"
      + "      </div>\n"
    else
      waitlist_form("apple"; t("wl_h"); t("wl_sub"); t("wl_fine");
        apple_device("iphone"; "phone"; "iPhone") + apple_device("ipad"; "tablet"; "iPad")
        + apple_device("appletv"; "tv"; "Apple TV"))
    end;
  def page_apple:
    "/apple/" as $path
    | $tpl
    | expand(common + {canonical: (url($path; $lang) | h)};
        {hreflang: hreflang($path), nav: nav("apple"), banner: apple_banner,
         stage: apple_stage, gallery: apple_gallery, does: apple_does, facts: apple_facts,
         waitlist: apple_waitlist, links: apple_links,
         # In the App Store: the way there. Until then the waiting list,
         # under the headline - the form itself is further down the page;
         # the button goes down to it (#waitlist, no script).
         store: (if $APPLE_STORE == "" then
           "      <div class=\"cta-row\"><a class=\"btn primary\" href=\"#waitlist\"><svg class=\"btn-ico\" viewBox=\"0 0 24 24\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M12 5v13m0 0-5-5m5 5 5-5\"/></svg>\(t("wl_join") | h)</a></div>\n"
           else
           "      <div class=\"cta-row\"><a class=\"btn primary\" href=\"\($APPLE_STORE | h)\" rel=\"noopener\">\(t("apple_store_btn") | h)</a></div>\n" end)});

# -- android/: dopeIPTV for Android ------------------------------------------
# The Android app's own page, made as the Apple app's and in its looks: what
# it is, its pictures, what it does, that it is private, what you need and
# the waiting list for its test. Its words are android_* and wla_* in
# site/lang/ (and the Apple page's where they are the same); whether it is on
# Google Play yet, and its pictures, site/android.json. The testers' own
# hidden page is linked from nowhere (donate/test_android_test_page.py).
  def android_shot_path:
    if type == "string" and test("^/android/shots/[A-Za-z0-9_-][A-Za-z0-9._-]{0,80}\\.(png|jpe?g|webp)$")
       and (test("\\.\\.") | not) then . else null end;
  def android_gallery:
    ($ANDROID.shots // {} | if type == "object" then . else {} end) as $SH
    | [[["tv", t("android_tv"), "tv", "apple_tv_p"], ["ipad", t("android_tablet"), "ipad", "apple_ipad_p"], ["iphone", t("android_phone"), "iphone", "apple_iphone_p"]][]
       | . as [$k, $name, $shape, $where]
       | {k: $shape, name: $name, where: $where, icon: ({tv: "tv", ipad: "tablet", iphone: "phone"}[$k]),
          shots: [($SH[{tv: "tv", ipad: "tablet", iphone: "phone"}[$k]] // [] | if type == "array" then . else [] end)[]
                  | select(type == "object")
                  | {light: (.light | android_shot_path), dark: (.dark | android_shot_path),
                     alt: (.alt // "" | if type == "string" then . else "" end)}
                  | select(.light != null)]}] as $groups
    | (if ([$groups[].shots | length] | add) == 0 then "      <p class=\"ap-shots-soon\">\(t("apple_shots_soon") | h)</p>\n" else "" end)
      + ([$groups[] as $g
          | "      <div class=\"ap-group ap-and ap-group-\($g.k)\">\n"
            + "        <h3 class=\"ap-group-h\">\($g.name | h) <span>\(t($g.where) | h)</span></h3>\n"
            + "        <ul class=\"ap-row\">\n"
            + (if ($g.shots | length) == 0 then
                 [range(3) | "          <li class=\"ap-slot\" aria-hidden=\"true\"><span class=\"ap-frame\">\(apple_svg($g.icon; "ap-slot-ic"))</span></li>\n"] | add
               else
                 [$g.shots | to_entries[] | .key as $i | .value as $s
                  | (if $s.alt != "" then t($s.alt) else t("apple_shot_alt") end
                     | gsub("%DEVICE%"; $g.name) | gsub("%N%"; fmt_count($i + 1)) | h) as $alt
                  | ($s.light | apple_shot_v) as $light | ($s.dark | apple_shot_v) as $dark
                  | "          <li><a class=\"ap-shot\" href=\"\($light | h)\"><span class=\"ap-frame\"><picture>"
                    + (if $dark != null then "<source srcset=\"\($dark | h)\" media=\"(prefers-color-scheme: dark)\">" else "" end)
                    + "<img src=\"\($light | h)\" alt=\"\($alt)\" loading=\"lazy\" decoding=\"async\"></picture></span></a></li>\n"] | add
               end)
            + "        </ul>\n"
            + "      </div>\n"] | add);
  # The app on its three screens under the headline, as apple_stage: the dark
  # pictures in both themes.
  def android_stage:
    def pic($dev; $cls; $name; $alt; $w; $hh):
      "        <span class=\"ap-st \($cls)\"><img src=\"\("/android/shots/\($name)-dark.webp" | apple_shot_v)\" width=\"\($w)\" height=\"\($hh)\" alt=\"\(t($alt) | gsub("%DEVICE%"; t($dev)) | h)\" decoding=\"async\"></span>\n";
    "      <div class=\"wrap ap-stage\">\n"
    + pic("android_tv"; "ap-st-tv"; "tv-home"; "apple_alt_home"; 1920; 1080)
    + pic("android_tablet"; "ap-st-ipad"; "tablet-guide"; "apple_alt_guide"; 1376; 860)
    + pic("android_phone"; "ap-st-phone"; "phone-player"; "apple_alt_player"; 660; 1467)
    + "      </div>\n";
  def android_does:
    apple_does_icons as $IC
    | "      <ul class=\"ap-does-list\">\n"
      + ([($ANDROID.does // [])[] | select(type == "string" and ($IC[.] != null))
          | "        <li><span class=\"ap-ic\" aria-hidden=\"true\"><svg viewBox=\"0 0 24 24\" focusable=\"false\">\($IC[.])</svg></span><h3>\(t("apple_does_" + . + "_h") | h)</h3><p>\(t((if IN("home", "favs") then "android_does_" else "apple_does_" end) + .) | h)</p></li>\n"]
         | add // "")
      + "      </ul>\n";
  # The Apple page's form (apple_waitlist), its own list and devices: the
  # service finds it the same way (donate/waitlist.py).
  def android_waitlist:
    if $PLAY_STORE != "" then
      "      <div class=\"ap-end\">\n"
      + "        <h2 id=\"ap-end-h\">\(t("android_h") | h)</h2>\n"
      + "        <a class=\"btn primary\" href=\"\($PLAY_STORE | h)\" rel=\"noopener\">\(t("android_play_btn") | h)</a>\n"
      + "      </div>\n"
    else
      waitlist_form("android"; t("wla_h"); t("wla_sub"); t("wla_fine");
        apple_device("phone"; "phone"; t("android_phone") | h) + apple_device("tablet"; "tablet"; t("android_tablet") | h)
        + apple_device("tv"; "tv"; t("android_tv") | h))
    end;
  def page_android:
    "/android/" as $path
    | $tpl
    | expand(common + {canonical: (url($path; $lang) | h)};
        {hreflang: hreflang($path), nav: nav("android"),
         stage: android_stage, gallery: android_gallery, does: android_does, facts: app_facts(t("android_private_p"); ""; " " + (t("android_need_more") | h)),
         waitlist: android_waitlist,
         store: (if $PLAY_STORE == "" then
           "      <div class=\"cta-row\"><a class=\"btn primary\" href=\"#waitlist\"><svg class=\"btn-ico\" viewBox=\"0 0 24 24\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M12 5v13m0 0-5-5m5 5 5-5\"/></svg>\(t("wl_join") | h)</a></div>\n"
           else
           "      <div class=\"cta-row\"><a class=\"btn primary\" href=\"\($PLAY_STORE | h)\" rel=\"noopener\">\(t("android_play_btn") | h)</a></div>\n" end)});

# -- apple/support/: the Apple app's support ---------------------------------
# The address App Store Connect is given as the app's Support URL (Apple asks
# for one): how to begin, the common questions, how to report a problem from
# the app, how to reach us. Its words are aps_* in site/lang/; a word the app
# shows on screen is *marked* there and drawn in bold, as the app names it in
# that language.

  def aps_words($k): t($k) | h | gsub("\\*(?<w>[^*]+)\\*"; "<b>\(.w)</b>");
  def page_apple_support:
    "/apple/support/" as $path
    | "<a href=\"mailto:\($SUPPORT | h)\">\($SUPPORT | h)</a>" as $mail
    | $tpl
    | expand(common + {canonical: (url($path; $lang) | h)};
        {hreflang: hreflang($path), nav: nav("apple-support"), banner: apple_banner,
         steps: ([range(1; 4) as $i
           | "          <li><span class=\"aps-n\" aria-hidden=\"true\">\(fmt_count($i))</span><p>\(aps_words("aps_step\($i)"))</p></li>\n"] | add),
         more: aps_words("aps_start_more"),
         faq: ([range(1; 6) as $i
           | "        <details class=\"help-item\" id=\"q\($i)\">\n"
             + "          <summary><h3>\(t("aps_q\($i)") | h)</h3></summary>\n"
             + "          <div class=\"help-a\"><p>\(aps_words("aps_a\($i)"))</p></div>\n"
             + "        </details>\n"] | add),
         report: aps_words("aps_report_p"),
         contact: (t("aps_contact_p") | h | gsub("%EMAIL%"; $mail))});

# -- /apple/source/: FFmpeg's source, as the LGPL asks ------------------------------
# The Apple app includes FFmpeg as a separate dynamic library; its
# Acknowledgements screen links here. Each release it has included
# ($APPLE_SOURCES, apple.json's source), the newest first, its files served
# from public/apple/source/<version>/ with their size and SHA-256. Its words
# are English in every language's header and footer, as the app's
# acknowledgements are, its canonical the English page.

  def apsrc_size($n):
    if $n >= 1000000 then "\(($n / 100000 | round) / 10) MB"
    elif $n >= 1000 then "\(($n / 1000 | round)) kB"
    else "\($n) bytes" end;
  def apsrc_day:
    (split("-") | map(tonumber)) as [$y, $m, $d]
    | "\($d) \(["January", "February", "March", "April", "May", "June", "July", "August",
                 "September", "October", "November", "December"][$m - 1]) \($y)";
  def apsrc_key: [range(0; 40; 4) as $i | .[$i:$i + 4]] | join(" ");
  def apsrc_file($r; $kind; $what):
    ([$r.files[] | select(.kind == $kind)] | first) as $f
    | if $f == null then "" else
        "/apple/source/\($r.version)/\($f.name)" as $href
        | "          <li class=\"apsrc-file\">\n"
          + "            <a class=\"apsrc-name\" href=\"\($href | h)\" download><span dir=\"ltr\">\($f.name | h)</span></a>\n"
          + "            <span class=\"apsrc-what\">\($what | h) · \(apsrc_size($f.size) | h)</span>\n"
          + "            <span class=\"apsrc-sum\"><span class=\"apsrc-alg\">SHA-256</span> <code dir=\"ltr\">\($f.sha256 | h)</code></span>\n"
          + "          </li>\n" end;
  def apsrc_release($r; $newest):
    "      <section class=\"aps-sec apsrc-rel\" aria-labelledby=\"ffmpeg-\($r.version | gsub("\\."; "-"))\">\n"
    + "        <h2 id=\"ffmpeg-\($r.version | gsub("\\."; "-"))\">FFmpeg \($r.version | h)</h2>\n"
    + "        <p class=\"aps-note apsrc-since\">\(if $newest then "Added" else "In earlier versions of the app · added" end) <time datetime=\"\($r.added | h)\">\($r.added | apsrc_day | h)</time></p>\n"
    + "        <ul class=\"apsrc-files\">\n"
    + apsrc_file($r; "source"; "The source release from ffmpeg.org")
    + apsrc_file($r; "script"; "The script it was built with")
    + apsrc_file($r; "signature"; "FFmpeg's signature of the source")
    + apsrc_file($r; "licence"; "The licence, from the source")
    + "        </ul>\n"
    + "        <p class=\"aps-note\">The source release is signed with FFmpeg's release signing key, "
    + "<code class=\"apsrc-key\" dir=\"ltr\">\($r.key | apsrc_key | h)</code>; "
    + "it is also at <a href=\"https://ffmpeg.org/releases/\" rel=\"noopener\">ffmpeg.org/releases</a>.</p>\n"
    + "      </section>\n";
  def page_apple_source:
    "/apple/source/" as $path
    | $tpl
    | expand(common + {canonical: (url($path; "en") | h)};
        {banner: apple_banner, nav: nav("apple-source"),
         note: (if $lang == "en" then "" else
           "      <p class=\"apsrc-only\">\(t("apsrc_only_en") | h)</p>\n" end),
         releases: (if ($APPLE_SOURCES | length) == 0 then
           "      <p class=\"aps-note\">The source is being prepared.</p>\n"
           else ([$APPLE_SOURCES | to_entries[] | apsrc_release(.value; .key == 0)] | add) end)});

# -- 404.php --------------------------------------------------------------------

  def page_404: $tpl | expand(common; {nav: nav("")});

# -- the legal pages: /privacy/, /terms/, /payments/, /about/ -----------------
# The text ($body, site/legal/<language>/<page>.html, which sync-releases.sh
# picks by the same rule) is Swedish or English; a page in any other language
# says so in the reader's language and points its canonical at the English.

  def legal_langs: $L.text | keys;
  def legal_hreflang($path):
    ([legal_langs[] as $c
      | "<link rel=\"alternate\" hreflang=\"\($c | h)\" href=\"\(url($path; $c) | h)\">\n"] | add)
    + "<link rel=\"alternate\" hreflang=\"x-default\" href=\"\($SITE + $path | h)\">\n";
  # A legal page's contents (its <nav class="legal-toc">) beside the text
  # rather than in it: on a computer it stays in view as you read and marks
  # the part you are in (nav.js); on a phone it is folded up over the text.
  def legal_toc($label):
    # Split, not index(): jq's index() counts bytes and slicing counts
    # characters, so a page with å, ä or ö was cut in the wrong place.
    "<nav class=\"legal-toc\"" as $open
    | (. / $open) as $p
    | if ($p | length) < 2 then {toc: "", body: ., grid: ""} else
        (($p[1:] | join($open)) / "</nav>") as $q
        | {toc: ("      <aside class=\"legal-side\">\n        <details class=\"legal-tocbox\" open>\n"
                 + "          <summary>\($label | h)</summary>\n          " + $open + $q[0] + "</nav>\n"
                 + "        </details>\n      </aside>\n"),
           body: ($p[0] + ($q[1:] | join("</nav>"))), grid: " has-toc"}
      end;
  # "3. Title" headings: the number in a mark of its own.
  def legal_numbers:
    gsub("<h2 id=\"(?<id>[^\"]+)\">(?<n>[0-9]+)\\. "; "<h2 id=\"\(.id)\"><span class=\"lnum\">\(.n)</span>");
  # The payment terms (legal.json's source: the support page's own rules,
  # one text in two forms) as a page of the legal set: each folded question
  # a numbered section, who you pay the last, the contents as on the others.
  def as_terms($label):
    (. / "<details class=\"sp-q\" id=\"") as $p
    | [$p[1:][] | capture("^(?<id>[^\"]+)\">\\s*<summary><h3>(?<t>[\\s\\S]*?)</h3></summary>\\s*<div class=\"sp-a\">\\s*(?<c>[\\s\\S]*?)</div>\\s*</details>\\s*(?<rest>[\\s\\S]*)$")] as $qs
    | (if ($qs | length) == 0 then null else
         [$qs[-1].rest | capture("<div class=\"sp-company\" id=\"(?<id>[^\"]+)\">\\s*<h3>(?<t>[\\s\\S]*?)</h3>\\s*(?<c>[\\s\\S]*?)</div>")] | first end) as $co
    | ([$qs[] | {id, t, c}] + (if $co != null then [$co] else [] end)) as $secs
    | ($p[0] | gsub("<p class=\"sp-intro\">"; "<p>"))
      + "<nav class=\"legal-toc\" aria-label=\"\($label | h)\">\n<ol>\n"
      + ([$secs[] | "<li><a href=\"#\(.id)\">\(.t)</a></li>\n"] | add)
      + "</ol>\n</nav>\n\n"
      + ([$secs | to_entries[] | "<h2 id=\"\(.value.id)\">\(.key + 1). \(.value.t)</h2>\n\(.value.c | rtrimstr("\n"))\n\n"] | add);
  # The support page's questions: four short ones in the visitor's own
  # language, the whole of it in the payment terms (/payments/), and who is
  # paid - so the page is the visitor's language all through.
  def support_faq:
    "<a href=\"mailto:\($EMAIL | h)\">\($EMAIL | h)</a>" as $mail
    | "      <div class=\"sp-legal\">\n"
      + ([[["what", "support_fq_what"], ["refund", "support_fq_refund"]][]
         | . as [$id, $k]
         | "        <details class=\"sp-q\" id=\"\($id)\">\n"
           + "          <summary><h3>\(t($k + "_q") | h)</h3></summary>\n"
           + "          <div class=\"sp-a\"><p>\(t($k + "_a") | h | gsub("%EMAIL%"; $mail))</p></div>\n"
           + "        </details>\n"] | add)
      + "        <p class=\"sp-more\"><a href=\"/payments/\">\(t("support_fq_more") | h)</a></p>\n"
      + "        <div class=\"sp-company\" id=\"company\">\n"
      + "          <h3>\(t("support_who_h") | h)</h3>\n"
      + "          <p>\($COMPANY | h) · \(t("foot_orgnr") | h) <bdi>\($ORGNR | h)</bdi> · \(t("foot_place") | gsub("%TOWN%"; $ADDRESS) | h)"
      + " · \(t("foot_vat") | h) <bdi>\($VAT | h)</bdi> · \($mail) · <a href=\"/about/#\(if $lang == "sv" then "foretaget" else "company" end)\">\(t("support_company_all") | h)</a></p>\n"
      + "        </div>\n"
      + "      </div>\n";
  # A page of the legal set at an address of its own (legal.json's paths:
  # the privacy policy of the app for iPhone, iPad and Apple TV at
  # /apple/privacy/), else at /<page>/.
  def legal_path($p): $L.paths[$p] // "/\($p)/";
  def page_legal:
    (if ($L.text | has($lang)) then $lang else "en" end) as $cl
    | $L.page[$page][$cl] as $P
    | $L.text[$cl] as $X
    | legal_path($page) as $path
    | (if $page == "support" then {toc: "", body: $body, grid: ""}
       else ($body | if $page == "payments" then as_terms($X.toc // "Contents") else . end
             | legal_numbers | legal_toc($X.toc // "Contents")) end) as $parts
    | $tpl
    # The support page in the visitor's own language; the legal set's
    # pages in the language they are written in.
    | expand(common + {title: (if $page == "support" then t("support_btn") else $P.title end | h),
                       desc: (if $page == "support" then t("support_p") else $P.desc end | h), clang: ($cl | h),
                       canonical: (url($path; $cl) | h), grid: $parts.grid};
        {hreflang: legal_hreflang($path), nav: nav($page),
         # The Apple app's privacy page has the Apple app's own: it and
         # FFmpeg's source - none of the site's rules.
         tabs: ((if $APPLE_PAGE then
                   [["/apple/privacy/", t("foot_privacy"), "apple-privacy"],
                    ["/apple/source/", t("apple_ffmpeg_link"), "apple-source"]]
                 else [($L.tabs // $L.pages)[] | ["/\(.)/", t("foot_\(.)"), .]] end)
           | [.[] | . as [$href, $label, $p]
              | "        <a href=\"\($href | h)\"\(if $p == $page then " aria-current=\"page\"" else "" end)>\($label | h)</a>\n"]
           | add),
         note: (if $cl == $lang then "" else
           "      <p class=\"legal-note\">\(t("legal_only_en") | h)</p>\n" end),
         # A page changed on a day of its own says that day (legal.json).
         meta: ("<time datetime=\"\($L.page[$page].updated // $L.updated | h)\">\($P.updated // $X.updated | h)</time> · \($X.governing | h)"
           + " <a href=\"\($path + "?lang=" + $X.link | h)\" hreflang=\"\($X.link | h)\" lang=\"\($X.link | h)\">\($X.other | h)</a>"),
         lede: (if ($P.lede // "") != "" then "        <p class=\"legal-lede\">\($P.lede | h)</p>\n" else "" end),
         toc: $parts.toc,
         body: (if $page == "support" then $body else $parts.body end),
         ways: (if $page == "support" then support_ways else "" end),
         faq: (if $page == "support" then support_faq else "" end)});

# -- /transparency/: Audit us -----------------------------------------------------
# What the privacy policy promises, shown in the code that does it. The words
# are the language's own (site/transparency/<lang>.html, the English where a
# language has none yet: $body, in $ARGS.named.blang); the code, the examples
# and the hosts are the same in all of them (site/transparency.json, made by
# tools/transparency.py from the app and the site at one version). In the
# words: <!--tp:code PART ID--> a block of code, <!--tp:ex PART KEY--> an
# example, <!--tp:tests PART--> the tests that check it, <!--tp:copy PART-->
# the button that copies the part's code with its question (.tp-ask),
# <!--tp:hosts KIND GROUP--> hosts the app's code names, %VERSION% and %REF%
# the version shown. A placeholder with nothing behind it stops the render.

  def tp_lines($a; $b): if $a == $b then "\($a)" else "\($a)–\($b)" end;
  def tp_code($TP; $sec; $id):
    ([$TP.code[$sec][]? | select(.id == $id)] | first) as $blk
    | if $blk == null then error("render.jq: no code \($sec) \($id) in transparency.json") else
      "<details class=\"tp-code\">\n"
      + "<summary><span class=\"tp-code-t\">\(t("tp_show_code") | h)</span> <span class=\"tp-code-f\" dir=\"ltr\">"
      + ([$blk.parts[] | "<a href=\"\(.url | h)\" rel=\"noopener\" title=\"\(t("tp_on_github") | h)\">\(.path | split("/") | last | h) \(tp_lines(.start; .end))</a>"] | join(" · "))
      + "</span></summary>\n"
      + ([$blk.parts[]
          | "<div class=\"tp-src\" data-for=\"\($sec | h)\" data-head=\"\(.path | h):\(tp_lines(.start; .end)) (dopeIPTV \($TP.version | h)) \(.url | h)\">\n"
            + "<a class=\"tp-src-h\" href=\"\(.url | h)\" rel=\"noopener\" dir=\"ltr\"><bdi>\(.path | h)</bdi> · \(t("tp_lines") | h) \(tp_lines(.start; .end))</a>\n"
            + "<pre><code>\(.code | h)</code></pre>\n</div>\n"] | add)
      + "</details>" end;
  def tp_ex($TP; $sec; $key):
    ($TP.examples[$sec][$key] // null) as $x
    | if $x == null then error("render.jq: no example \($sec) \($key) in transparency.json")
      else "<pre class=\"tp-ex\" dir=\"ltr\"><code>\($x | h)</code></pre>" end;
  def tp_tests($TP; $sec):
    if ($TP.tests[$sec] // []) == [] then error("render.jq: no tests \($sec) in transparency.json") else
      "<ul class=\"tp-tests\">\n"
      + ([$TP.tests[$sec][] | "<li><a href=\"\(.url | h)\" rel=\"noopener\"><code>\(.name | h)</code></a></li>\n"] | add)
      + "</ul>" end;
  def tp_hosts($TP; $kind; $group):
    [$TP.hosts[]? | select(.kind == $kind and .group == $group)] as $hs
    | if $hs == [] then error("render.jq: no \($kind) hosts \($group) in transparency.json") else
      [$hs[] | "<a class=\"tp-host\" href=\"\(.where[0].url | h)\" rel=\"noopener\" title=\"\(.where[0].path | h):\(.where[0].line)\"><code>\(.host | h)</code></a>"]
      | join(if $kind == "name" then ", " else "\n" end) end;
  def page_transparency:
    ($ARGS.named.tpfile[0] // error("render.jq: no transparency.json")) as $TP
    | ($ARGS.named.blang // "" | if . == "" then "en" else . end) as $bl
    | ($ARGS.named.tplangs // ["en"]) as $TPL
    | "/transparency/" as $path
    | ($body
       | gsub("%VERSION%"; $TP.version | h) | gsub("%REF%"; $TP.ref | h)
       | gsub("<!--tp:code (?<s>[a-z]+) (?<i>[a-z]+)-->"; tp_code($TP; .s; .i))
       | gsub("<!--tp:ex (?<s>[a-z]+) (?<k>[a-z]+)-->"; tp_ex($TP; .s; .k))
       | gsub("<!--tp:tests (?<s>[a-z]+)-->"; tp_tests($TP; .s))
       | gsub("<!--tp:hosts (?<k>[a-z]+) (?<g>[a-z]+)-->"; tp_hosts($TP; .k; .g))
       | gsub("<!--tp:copyall-->";
           "<p class=\"tp-copy-row\"><button type=\"button\" class=\"btn primary tp-copy\" data-for=\"all\" data-done=\"\(t("tp_copied") | h)\" hidden>\(t("tp_copy_all") | h)</button></p>")
       | gsub("<!--tp:copy (?<s>[a-z]+)-->";
           "<p class=\"tp-copy-row\"><button type=\"button\" class=\"btn primary tp-copy\" data-for=\"\(.s)\" data-done=\"\(t("tp_copied") | h)\" hidden>\(t("tp_copy") | h)</button></p>")
       | legal_numbers | legal_toc(t("tp_toc"))) as $parts
    | $tpl
    | expand(common + {title: (t("tp_title") | h), desc: (t("tp_desc") | h), blang: ($bl | h),
                       bdir: (if ($S.rtl | index($bl)) then "rtl" else "ltr" end),
                       canonical: (url($path; $bl) | h), grid: $parts.grid,
                       tpjs: ($asset_urls["/transparency.js"] // "/transparency.js" | h)};
        {hreflang: (([$TPL[] as $c
           | "<link rel=\"alternate\" hreflang=\"\($c | h)\" href=\"\(url($path; $c) | h)\">\n"] | add)
           + "<link rel=\"alternate\" hreflang=\"x-default\" href=\"\($SITE + $path | h)\">\n"),
         nav: nav("transparency"),
         tabs: ([($L.tabs // $L.pages)[] as $p
           | "        <a href=\"/\($p | h)/\"\(if $p == "transparency" then " aria-current=\"page\"" else "" end)>\(t("foot_\($p)") | h)</a>\n"]
           | add),
         note: (if $bl == $lang then "" else
           "      <p class=\"legal-note\">\(t("tp_only_en") | h)</p>\n" end),
         lede: "        <p class=\"legal-lede\">\(t("tp_lede") | h)</p>\n",
         meta: (t("tp_meta") | h | gsub("%VERSION%"; $TP.version | h) | gsub("%DATE%"; fmt_date_in($TP.made; $bl) | h)),
         toc: $parts.toc, body: $parts.body});

# -- /player/: the player, to try ---------------------------------------------------
# Its words (English where a language has none), its numbers and where they
# come from are site/player.json; templates/player.html draws them and
# public/player.js moves them. A picture a decimal comma is written with is
# the language's own words' business, never the script's alone (data-end).
  # The comparison with FFmpeg (player.json compare): a group of rows for each
  # computer and number of cores, each program's bar with a dot for every run.
  def pl_num($bl):
    ($F.formats[$bl] // {group: ",", digits: "0123456789"}) as $f
    | (if $f.group == "," then "." elif $f.group == "\u066c" then "\u066b" else "," end) as $dot
    | (if . >= 100 then round else (. * 10 | round / 10) end) | (tostring + (if . < 100 and . == floor then ".0" else "" end))
    | (if contains(".") then sub("\\."; $dot) elif length > 3 then .[:-3] + $f.group + .[-3:] else . end)
    | localdigits($f.digits);
  def pl_cmp_bar($x; $top; $was):
    "<svg class=\"pv-cb\(if $was then " is-ff" else "" end)\" aria-hidden=\"true\" focusable=\"false\"><rect width=\"\($x.fps / $top * 10000 | round / 100)%\" height=\"16\" y=\"2\" rx=\"4\"/></svg>";
  # How far the player is from FFmpeg, in words: under ten percent either way is on a par.
  def pl_diff($c; $w; $bl):
    (($c.ours.fps / $c.ffmpeg.fps - 1) * 100 | round) as $d
    | (if $d >= 10 then ["is-up", $w.d_up] elif $d <= -10 then ["is-down", $w.d_down] else ["is-same", $w.d_same] end) as $s
    | "<span class=\"pv-diff \($s[0])\">\($s[1] | gsub("%N%"; $d | fabs | tostring | localdigits(($F.formats[$bl] // {digits: "0123456789"}).digits)) | h)</span>";
  # What it plays, to look at: a card a group, its number and its formats as
  # tiles; player.js picks the device and fades what that one does not play.
  def pl_cards($P; $w; $bl):
    def n: tostring | localdigits(($F.formats[$bl] // {digits: "0123456789"}).digits);
    {g_pic: ["d_pic", "<rect x=\"3\" y=\"5\" width=\"18\" height=\"12\" rx=\"2.4\"/><path d=\"M9 20.5h6\"/>"],
     g_snd: ["d_snd", "<path d=\"M4 10v4M8 7v10M12 4v16M16 8v8M20 10.5v3\"/>"],
     g_box: ["d_box", "<path d=\"M3.5 7.5A2.5 2.5 0 0 1 6 5h3.2l2 2.4H18a2.5 2.5 0 0 1 2.5 2.5v6.6A2.5 2.5 0 0 1 18 19H6a2.5 2.5 0 0 1-2.5-2.5z\"/>"],
     g_sub: ["d_sub", "<rect x=\"3\" y=\"5\" width=\"18\" height=\"14\" rx=\"2.4\"/><path d=\"M7 15h5M15 15h2M7 11.5h2M12 11.5h5\"/>"]} as $look
    | "<div class=\"pk\">\n"
    + ([$P.formats | to_entries[] | .key as $k
        | [.value[] | select(.[2] == null)] as $f | ([$f[] | select(.[1] == "pa")] | length) as $ap
        | "<div class=\"pk-card\"><div class=\"pk-top\"><svg viewBox=\"0 0 24 24\" aria-hidden=\"true\" focusable=\"false\">\($look[$k][1])</svg><b data-pc=\"\($f | length | n)\" data-ap=\"\($ap | n)\" aria-hidden=\"true\">\($f | length | n)</b></div>"
          + "<h3>\($w[$k] | h)</h3><p>\($w[$look[$k][0]] | h)</p><ul>"
          + ([$f[] | "<li\({p: " class=\"not-ap\"", pq: " class=\"part-ap\""}[.[1]] // "")>\(.[0] | h)\({p: $w.not_ap, pq: $w.part_ap}[.[1]] | if . then "<span class=\"sr-only\"> (\(h))</span>" else "" end)</li>"] | add)
          + "</ul></div>\n"] | add) + "</div>\n";
  # What it plays: a group a table, a format a row, a tick or a dash a column.
  def pl_formats($P; $w):
    def cell($on): "<td class=\"\(if $on then "is-yes" else "is-no" end)\">"
      + (if $on then "<svg viewBox=\"0 0 24 24\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M5 12.5l4.6 4.6L19 7.5\"/></svg>"
         else "<svg viewBox=\"0 0 24 24\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M8 12h8\"/></svg>" end)
      + "<span class=\"sr-only\">\(if $on then $w.yes else $w.no end | h)</span></td>";
    "<div class=\"pf\">\n"
    + ([$P.formats | to_entries[]
        | "<table><thead><tr><th scope=\"col\">\($w[.key] | h)</th><th scope=\"col\">\($w.col_pc | h)</th><th scope=\"col\">\($w.col_ap | h)</th></tr></thead><tbody>\n"
          + ([.value[]
              | "<tr><th scope=\"row\">\(.[0] | h)</th>\(cell(.[1] | contains("p")))\(if .[1] == "pq" then "<td class=\"is-part\">\($w.partly | h)</td>" else cell(.[1] | contains("a")) end)</tr>\n"] | add)
          + "</tbody></table>\n"] | add) + "</div>\n";
  def pl_compare($P; $w; $bl):
    [("pc", "mac") as $m | ("all", "1", "2", "4k") as $v
      | [$P.compare.cases[] | select(.on == $m and .view == $v)] as $c
      | ([$c[] | .ours.fps, .ffmpeg.fps] | max) as $top
      | "        <div class=\"pv-cg\" data-on=\"\($m)\" data-view=\"\($v)\"><h3>\($w["c_" + $m] | h) · \($w.c_cores | h): \($w["c_v" + $v] | h)</h3><ul>\n"
        + ([$c[] | "          <li><p class=\"pv-ch\"><b>\(.format | h)</b>\(pl_diff(.; $w; $bl))</p>"
            + ([{x: .ours, n: $w.c_ours, was: false}, {x: .ffmpeg, n: "FFmpeg", was: true}
                | "<span class=\"pv-cr\"><span class=\"pv-cn\">\(.n | h)</span>\(.x as $x | .was as $was | pl_cmp_bar($x; $top; $was))<span class=\"pv-cv\"><b>\(.x.fps | pl_num($bl))</b><span class=\"sr-only\"> \($w.c_fps | h)</span></span></span>"] | add)
            + "</li>\n"] | add) + "        </ul></div>\n"] | add;
  def pl_compare_table($P; $w; $bl):
    [("pc", "mac") as $m
      | "<details class=\"pl-how pl-all\"><summary>\($w.c_tab + $w["c_" + $m] | h)</summary><div class=\"pl-wide\"><table><thead><tr><th scope=\"col\">\($w.c_fmt | h)</th><th scope=\"col\">\($w.c_cores | h)</th><th scope=\"col\">\($w.c_ours | h), \($w.c_fps | h)</th><th scope=\"col\">FFmpeg, \($w.c_fps | h)</th><th scope=\"col\">\($w.c_ours | h), \($w.c_cpu | h)</th><th scope=\"col\">FFmpeg, \($w.c_cpu | h)</th></tr></thead><tbody>\n"
        + ([$P.compare.cases[] | select(.on == $m)
            | def runs: "<b>\(.fps | pl_num($bl))</b> (\(.runs | min | pl_num($bl))–\(.runs | max | pl_num($bl)))";
              "<tr><th scope=\"row\">\(.format | h)</th><td>\($w["c_v" + .view] | h)</td><td>\(.ours | runs)</td><td>\(.ffmpeg | runs)</td><td>\(.ours.cpu | pl_num($bl)) s</td><td>\(.ffmpeg.cpu | pl_num($bl)) s</td></tr>\n"] | add)
        + "</tbody></table></div></details>\n"] | add;
  # Beside mpv and VLC: six cards of what the tech page's charts measured,
  # the same numbers (tech.charts beside_*), in this language's own figures.
  def pl_beside($P; $w; $bl):
    ($F.formats[$bl] // {group: ",", digits: "0123456789"}) as $f
    | (if $f.group == "," then "." elif $f.group == "\u066c" then "\u066b" else "," end) as $dot
    | [["uhd", "uhd"], ["cores", "hd"], ["mem_hd", "rh"], ["mem_uhd", "ru"], ["start", "st"], ["away", "aw"]
        | . as [$c, $k] | $P.tech.charts["beside_" + $c] as $x
        | "        <li><h3>\($w["m_" + $k] | h)</h3><p>\($w["m_" + $k + "_s"] | h)</p>\n"
          + ([$x.rows | to_entries[] | .key as $i | .value
              | "          <span class=\"pv-cr\"><span class=\"pv-cn\">\(.en[0] | h)</span><svg class=\"pv-cb\(if $i > 0 then " is-ff" else "" end)\" aria-hidden=\"true\" focusable=\"false\"><rect width=\"\(.value / ([$x.rows[].value] | max) * 10000 | round / 100)%\" height=\"16\" y=\"2\" rx=\"4\"/></svg><span class=\"pv-cv\"><b>\(.en[1] | sub("\\."; $dot) | localdigits($f.digits))</b></span></span>\n"] | add)
          + "        </li>\n"] | add;
  def page_player:
    ($ARGS.named.plfile[0] // error("render.jq: no player.json")) as $P
    | (if $P.text[$lang] then $lang else "en" end) as $bl
    | $P.text[$bl] as $w
    | "/player/" as $path
    | $tpl
    | expand(common + ($w | with_entries(.key |= "p_" + . | .value |= h))
             + {blang: $bl, bdir: (if ($S.rtl | index($bl)) then "rtl" else "ltr" end), canonical: (url($path; $bl) | h),
                pljs: ($asset_urls["/player.js"] // "/player.js" | h)};
        {hreflang: (([$avail[] | select($P.text[.] != null) | . as $c
           | "<link rel=\"alternate\" hreflang=\"\($c)\" href=\"\(url($path; $c) | h)\">\n"] | add)
           + "<link rel=\"alternate\" hreflang=\"x-default\" href=\"\($SITE + $path | h)\">\n"),
         nav: nav("player"),
         note: (if $bl == $lang then "" else "      <p class=\"legal-note\">\(t("tp_only_en") | h)</p>\n" end),
         formats: pl_cards($P; $w; $bl),
         compare: pl_compare($P; $w; $bl),
         beside: pl_beside($P; $w; $bl),
         dots: ([$P.dots | to_entries[] | . as $g | range($g.value) | "<i class=\"g\($g.key + 1)\"></i>"] | add),
         about: ("        <ul>\n" + ([$P.about[$bl][] | "          <li>\(h)</li>\n"] | add) + "        </ul>\n")});

# /player/tech/: the same, to read. A chart is rows of plain HTML with an SVG
# mark each in percent: it fits a phone, needs no script and no inline style,
# and every value stands beside its mark.
  def pl_bar($r; $top):
    (if $r.value <= 0 then 0 else ([$r.value / $top * 100, 0.8] | max) end) as $w
    | "<svg class=\"pl-mark\(if $r.muted then " pl-was" else "" end)\" aria-hidden=\"true\" focusable=\"false\"><line class=\"pl-base\" x1=\"0.5\" x2=\"0.5\" y1=\"0\" y2=\"100%\"/>"
      + (if $w == 0 then "" else "<rect x=\"0\" y=\"4\" width=\"\($w)%\" height=\"16\" rx=\"4\"/><rect x=\"0\" y=\"4\" width=\"\([$w / 2, 1] | min)%\" height=\"16\"/>" end)
      + "</svg>";
  def pl_chart($P; $id; $bl):
    ($P.tech.charts[$id] // error("render.jq: no chart \($id) in player.json")) as $c
    | $c[$bl] as $w | $P.tech[$bl] as $tx
    | "<figure class=\"pl-fig\">\n<figcaption><b>\($w.title | h)</b> <span>\($w.sub | h)</span></figcaption>\n"
      + (if $c.kind == "times" then
           "<ul class=\"pl-rows pl-times\">\n"
           + ([$c.rows[] | .[$bl][0] as $x
               | "<li><span class=\"pl-name\">\($x | h)<span class=\"sr-only\">: \([.at[] | tostring] | join(", ")) s</span></span><svg class=\"pl-mark\" aria-hidden=\"true\" focusable=\"false\"><line class=\"pl-line\" x1=\"0\" x2=\"100%\" y1=\"12\" y2=\"12\"/>"
                 + ([.at[] | "<circle cx=\"\(1.5 + . / $c.max * 97)%\" cy=\"12\" r=\"5\"><title>\(.) s</title></circle>"] | add) + "</svg></li>\n"] | add)
           + "<li class=\"pl-axis\" aria-hidden=\"true\"><span class=\"pl-name\"></span><svg class=\"pl-mark\" focusable=\"false\">"
           + ([range(0; $c.max + 1; 15) | "<text x=\"\(1.5 + . / $c.max * 97)%\" y=\"14\" text-anchor=\"\(if . == 0 then "start" elif . == $c.max then "end" else "middle" end)\">\(.) s</text>"] | add)
           + "</svg></li>\n</ul>\n"
         else
           "<ul class=\"pl-rows\">\n"
           + ([$c.rows[] | . as $r | .[$bl] as $x
               | "<li><span class=\"pl-name\">\($x[0] | h)</span>\(pl_bar($r; $c.max))<span class=\"pl-val\">\($x[1] | h)</span></li>\n"] | add) + "</ul>\n" end)
      + "<details class=\"pl-how\"><summary>\($tx.how | h)</summary><p>\($w.how | h)</p></details>\n</figure>";
  def page_player_tech:
    ($ARGS.named.plfile[0] // error("render.jq: no player.json")) as $P
    | (if $ARGS.named.blang == "sv" then "sv" else "en" end) as $bl
    | $P.tech[$bl] as $w
    | "/player/tech/" as $path
    | ($body | gsub("<!--pl:chart (?<i>[a-z_]+)-->"; pl_chart($P; .i; $bl)) | gsub("<!--pl:formats-->"; pl_formats($P; $P.text[$bl])) | gsub("<!--pl:compare-->"; pl_compare_table($P; $P.text[$bl]; $bl)) | legal_toc(t("tp_toc"))) as $parts
    | $tpl
    | expand(common + {title: ($w.title | h), desc: ($w.desc | h), back: ($w.back | h), blang: $bl, bdir: "ltr",
                       canonical: (url($path; $bl) | h), grid: $parts.grid};
        {hreflang: (([("en", "sv") as $c
           | "<link rel=\"alternate\" hreflang=\"\($c)\" href=\"\(url($path; $c) | h)\">\n"] | add)
           + "<link rel=\"alternate\" hreflang=\"x-default\" href=\"\($SITE + $path | h)\">\n"),
         nav: nav("player-tech"),
         note: (if $bl == $lang then "" else "      <p class=\"legal-note\">\(t("tp_only_en") | h)</p>\n" end),
         lede: "        <p class=\"legal-lede\">\($w.lede | h)</p>\n",
         toc: $parts.toc, body: $parts.body});

# -- sitemap.php ------------------------------------------------------------------

  def page_sitemap:
    [["/", (if ($R.published_at | truthy) then (try ($R.published_at | tostring | fromdateiso8601) catch null) else null end)],
     ["/help/", $help_mtime], ["/features/", $help_mtime], ["/server/", $help_mtime], ["/apple/", $help_mtime], ["/android/", $help_mtime],
     ["/apple/support/", $help_mtime], ["/player/", $help_mtime]] as $pages
    | "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
      + "<urlset xmlns=\"http://www.sitemaps.org/schemas/sitemap/0.9\" xmlns:xhtml=\"http://www.w3.org/1999/xhtml\">\n"
      + ([$pages[] as [$path, $ts] | $avail[] as $code
          | "  <url>\n"
            + "    <loc>\(url($path; $code) | h)</loc>\n"
            + (if $ts != null and $ts != 0 then "    <lastmod>\($ts | strftime("%Y-%m-%d"))</lastmod>\n" else "" end)
            + ([$avail[] as $alt
                | "    <xhtml:link rel=\"alternate\" hreflang=\"\($alt | h)\" href=\"\(url($path; $alt) | h)\"/>\n"] | add)
            + "    <xhtml:link rel=\"alternate\" hreflang=\"x-default\" href=\"\($SITE + $path | h)\"/>\n"
            + "  </url>\n"] | add)
      # FFmpeg's source for the Apple app, in English alone.
      + (if ($APPLE_SOURCES | length) == 0 then "" else
          "  <url>\n    <loc>\(url("/apple/source/"; "en") | h)</loc>\n"
          + "    <lastmod>\($APPLE_SOURCES[0].added | h)</lastmod>\n  </url>\n" end)
      # The Android app's privacy policy, a page of its own in English.
      + "  <url>\n    <loc>\($SITE)/android/privacy/</loc>\n  </url>\n"
      # The legal pages, in the languages they are written in.
      + ([($L.pages + ($L.apps // []))[] as $p | legal_langs[] as $code
          | legal_path($p) as $path
          | "  <url>\n"
            + "    <loc>\(url($path; $code) | h)</loc>\n"
            + "    <lastmod>\($L.page[$p].updated // $L.updated | h)</lastmod>\n"
            + ([legal_langs[] as $alt
                | "    <xhtml:link rel=\"alternate\" hreflang=\"\($alt | h)\" href=\"\(url($path; $alt) | h)\"/>\n"] | add)
            + "    <xhtml:link rel=\"alternate\" hreflang=\"x-default\" href=\"\($SITE + $path | h)\"/>\n"
            + "  </url>\n"] | add)
      # The player's page to read, in English and Swedish.
      + ([("en", "sv") as $code
          | "  <url>\n    <loc>\(url("/player/tech/"; $code) | h)</loc>\n"
            + "    <lastmod>\($ARGS.named.plfile[0].updated | h)</lastmod>\n"
            + ([("en", "sv") as $alt
                | "    <xhtml:link rel=\"alternate\" hreflang=\"\($alt)\" href=\"\(url("/player/tech/"; $alt) | h)\"/>\n"] | add)
            + "    <xhtml:link rel=\"alternate\" hreflang=\"x-default\" href=\"\($SITE + "/player/tech/" | h)\"/>\n  </url>\n"] | add)
      # Audit us, in the languages it is written in.
      + (($ARGS.named.tpfile[0] // null) as $TP | ($ARGS.named.tplangs // []) as $TPL
         | if $TP == null then "" else
           ([$TPL[] as $code
             | "  <url>\n"
               + "    <loc>\(url("/transparency/"; $code) | h)</loc>\n"
               + "    <lastmod>\($TP.made | h)</lastmod>\n"
               + ([$TPL[] as $alt
                   | "    <xhtml:link rel=\"alternate\" hreflang=\"\($alt | h)\" href=\"\(url("/transparency/"; $alt) | h)\"/>\n"] | add)
               + "    <xhtml:link rel=\"alternate\" hreflang=\"x-default\" href=\"\($SITE + "/transparency/" | h)\"/>\n"
               + "  </url>\n"] | add // "") end)
      + "</urlset>\n";

  if $page == "index" then page_index
  elif $page == "help" then page_help
  elif $page == "features" then page_features
  elif $page == "server" then page_server
  elif $page == "404" then page_404
  elif $page == "sitemap" then page_sitemap
  elif $page == "transparency" then page_transparency
  elif $page == "player" then page_player
  elif $page == "player-tech" then page_player_tech
  elif $page == "apple" then page_apple
  elif $page == "android" then page_android
  elif $page == "apple-support" then page_apple_support
  elif $page == "apple-source" then page_apple_source
  elif (($L.pages + ($L.apps // [])) | index($page)) != null then page_legal
  else error("render.jq: unknown page \($page)") end
