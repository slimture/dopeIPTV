; What the installer says when dopeIPTV is open in the folder it installs
; into (dopeiptv.nsi, CloseBeforeInstalling): asked once, then told if it is
; still open. Read as UTF-8 (!include /CHARSET=UTF8). A language this NSIS
; does not ship is left out, as dopeiptv.nsi's LANG macro leaves it out.

LangString DopeCloseFirst ${LANG_ENGLISH} "dopeIPTV is open and has to close before it can be installed. Close it now? Anything playing stops."
LangString DopeStillOpen ${LANG_ENGLISH} "dopeIPTV is still open. Close it, then try again."

!ifdef LANG_SWEDISH
  LangString DopeCloseFirst ${LANG_SWEDISH} "dopeIPTV är öppet och måste stängas innan det kan installeras. Stänga det nu? Det som spelas stoppas."
  LangString DopeStillOpen ${LANG_SWEDISH} "dopeIPTV är fortfarande öppet. Stäng det och försök sedan igen."
!endif
!ifdef LANG_GERMAN
  LangString DopeCloseFirst ${LANG_GERMAN} "dopeIPTV ist geöffnet und muss geschlossen werden, bevor es installiert werden kann. Jetzt schließen? Die Wiedergabe wird beendet."
  LangString DopeStillOpen ${LANG_GERMAN} "dopeIPTV ist noch geöffnet. Schließe es und versuche es dann erneut."
!endif
!ifdef LANG_FRENCH
  LangString DopeCloseFirst ${LANG_FRENCH} "dopeIPTV est ouvert et doit être fermé avant de pouvoir être installé. Le fermer maintenant ? La lecture en cours s'arrête."
  LangString DopeStillOpen ${LANG_FRENCH} "dopeIPTV est toujours ouvert. Fermez-le, puis réessayez."
!endif
!ifdef LANG_SPANISH
  LangString DopeCloseFirst ${LANG_SPANISH} "dopeIPTV está abierto y debe cerrarse antes de instalarlo. ¿Cerrarlo ahora? Lo que se esté reproduciendo se detendrá."
  LangString DopeStillOpen ${LANG_SPANISH} "dopeIPTV sigue abierto. Ciérralo y vuelve a intentarlo."
!endif
!ifdef LANG_ITALIAN
  LangString DopeCloseFirst ${LANG_ITALIAN} "dopeIPTV è aperto e deve essere chiuso prima di poterlo installare. Chiuderlo ora? La riproduzione in corso si interrompe."
  LangString DopeStillOpen ${LANG_ITALIAN} "dopeIPTV è ancora aperto. Chiudilo e riprova."
!endif
!ifdef LANG_PORTUGUESEBR
  LangString DopeCloseFirst ${LANG_PORTUGUESEBR} "O dopeIPTV está aberto e precisa ser fechado antes de ser instalado. Fechar agora? O que estiver tocando será interrompido."
  LangString DopeStillOpen ${LANG_PORTUGUESEBR} "O dopeIPTV ainda está aberto. Feche-o e tente novamente."
!endif
!ifdef LANG_DUTCH
  LangString DopeCloseFirst ${LANG_DUTCH} "dopeIPTV is geopend en moet worden gesloten voordat het kan worden geïnstalleerd. Nu sluiten? Wat er wordt afgespeeld, stopt."
  LangString DopeStillOpen ${LANG_DUTCH} "dopeIPTV is nog geopend. Sluit het en probeer het opnieuw."
!endif
!ifdef LANG_POLISH
  LangString DopeCloseFirst ${LANG_POLISH} "dopeIPTV jest otwarty i musi zostać zamknięty przed instalacją. Zamknąć go teraz? Odtwarzanie zostanie zatrzymane."
  LangString DopeStillOpen ${LANG_POLISH} "dopeIPTV jest nadal otwarty. Zamknij go i spróbuj ponownie."
!endif
!ifdef LANG_RUSSIAN
  LangString DopeCloseFirst ${LANG_RUSSIAN} "dopeIPTV открыт, и его нужно закрыть перед установкой. Закрыть сейчас? Воспроизведение будет остановлено."
  LangString DopeStillOpen ${LANG_RUSSIAN} "dopeIPTV всё ещё открыт. Закройте его и попробуйте снова."
!endif
!ifdef LANG_UKRAINIAN
  LangString DopeCloseFirst ${LANG_UKRAINIAN} "dopeIPTV відкрито, і його потрібно закрити перед встановленням. Закрити зараз? Відтворення буде зупинено."
  LangString DopeStillOpen ${LANG_UKRAINIAN} "dopeIPTV досі відкрито. Закрийте його та спробуйте ще раз."
!endif
!ifdef LANG_CROATIAN
  LangString DopeCloseFirst ${LANG_CROATIAN} "dopeIPTV je otvoren i mora se zatvoriti prije instalacije. Zatvoriti ga sada? Reprodukcija će se zaustaviti."
  LangString DopeStillOpen ${LANG_CROATIAN} "dopeIPTV je još uvijek otvoren. Zatvori ga i pokušaj ponovno."
!endif
!ifdef LANG_SERBIANLATIN
  LangString DopeCloseFirst ${LANG_SERBIANLATIN} "dopeIPTV je otvoren i mora da se zatvori pre instalacije. Zatvoriti ga sada? Reprodukcija će se zaustaviti."
  LangString DopeStillOpen ${LANG_SERBIANLATIN} "dopeIPTV je i dalje otvoren. Zatvorite ga i pokušajte ponovo."
!endif
!ifdef LANG_GREEK
  LangString DopeCloseFirst ${LANG_GREEK} "Το dopeIPTV είναι ανοιχτό και πρέπει να κλείσει πριν εγκατασταθεί. Να κλείσει τώρα; Η αναπαραγωγή θα σταματήσει."
  LangString DopeStillOpen ${LANG_GREEK} "Το dopeIPTV είναι ακόμη ανοιχτό. Κλείστε το και δοκιμάστε ξανά."
!endif
!ifdef LANG_TURKISH
  LangString DopeCloseFirst ${LANG_TURKISH} "dopeIPTV açık ve yüklenmeden önce kapatılması gerekiyor. Şimdi kapatılsın mı? Oynatılan içerik durur."
  LangString DopeStillOpen ${LANG_TURKISH} "dopeIPTV hâlâ açık. Kapat ve yeniden dene."
!endif
!ifdef LANG_ARABIC
  LangString DopeCloseFirst ${LANG_ARABIC} "dopeIPTV مفتوح ويجب إغلاقه قبل تثبيته. هل تريد إغلاقه الآن؟ سيتوقف ما يُعرض حاليًا."
  LangString DopeStillOpen ${LANG_ARABIC} "لا يزال dopeIPTV مفتوحًا. أغلقه ثم حاول مرة أخرى."
!endif
!ifdef LANG_HEBREW
  LangString DopeCloseFirst ${LANG_HEBREW} "dopeIPTV פתוח ויש לסגור אותו לפני ההתקנה. לסגור אותו עכשיו? מה שמתנגן ייעצר."
  LangString DopeStillOpen ${LANG_HEBREW} "dopeIPTV עדיין פתוח. סגרו אותו ונסו שוב."
!endif
!ifdef LANG_FARSI
  LangString DopeCloseFirst ${LANG_FARSI} "dopeIPTV باز است و پیش از نصب باید بسته شود. اکنون بسته شود؟ پخش متوقف می‌شود."
  LangString DopeStillOpen ${LANG_FARSI} "dopeIPTV هنوز باز است. آن را ببندید و دوباره تلاش کنید."
!endif
!ifdef LANG_HINDI
  LangString DopeCloseFirst ${LANG_HINDI} "dopeIPTV खुला है और इंस्टॉल करने से पहले इसे बंद करना होगा। इसे अभी बंद करें? जो चल रहा है वह रुक जाएगा।"
  LangString DopeStillOpen ${LANG_HINDI} "dopeIPTV अभी भी खुला है। इसे बंद करें, फिर दोबारा कोशिश करें।"
!endif
!ifdef LANG_URDU
  LangString DopeCloseFirst ${LANG_URDU} "dopeIPTV کھلا ہے اور انسٹال کرنے سے پہلے اسے بند کرنا ضروری ہے۔ کیا اسے ابھی بند کریں؟ جو چل رہا ہے وہ رک جائے گا۔"
  LangString DopeStillOpen ${LANG_URDU} "dopeIPTV ابھی بھی کھلا ہے۔ اسے بند کریں، پھر دوبارہ کوشش کریں۔"
!endif
!ifdef LANG_INDONESIAN
  LangString DopeCloseFirst ${LANG_INDONESIAN} "dopeIPTV sedang terbuka dan harus ditutup sebelum dapat dipasang. Tutup sekarang? Yang sedang diputar akan berhenti."
  LangString DopeStillOpen ${LANG_INDONESIAN} "dopeIPTV masih terbuka. Tutup, lalu coba lagi."
!endif
!ifdef LANG_VIETNAMESE
  LangString DopeCloseFirst ${LANG_VIETNAMESE} "dopeIPTV đang mở và cần được đóng trước khi cài đặt. Đóng ngay bây giờ? Nội dung đang phát sẽ dừng."
  LangString DopeStillOpen ${LANG_VIETNAMESE} "dopeIPTV vẫn đang mở. Hãy đóng nó rồi thử lại."
!endif
!ifdef LANG_THAI
  LangString DopeCloseFirst ${LANG_THAI} "dopeIPTV เปิดอยู่และต้องปิดก่อนจึงจะติดตั้งได้ ปิดเลยตอนนี้ไหม สิ่งที่กำลังเล่นอยู่จะหยุด"
  LangString DopeStillOpen ${LANG_THAI} "dopeIPTV ยังเปิดอยู่ ปิดแล้วลองอีกครั้ง"
!endif
!ifdef LANG_JAPANESE
  LangString DopeCloseFirst ${LANG_JAPANESE} "dopeIPTV が開いています。インストールする前に閉じる必要があります。今すぐ閉じますか？再生中のものは停止します。"
  LangString DopeStillOpen ${LANG_JAPANESE} "dopeIPTV はまだ開いています。閉じてからもう一度お試しください。"
!endif
!ifdef LANG_KOREAN
  LangString DopeCloseFirst ${LANG_KOREAN} "dopeIPTV가 열려 있습니다. 설치하기 전에 닫아야 합니다. 지금 닫을까요? 재생 중인 항목이 중지됩니다."
  LangString DopeStillOpen ${LANG_KOREAN} "dopeIPTV가 아직 열려 있습니다. 닫은 후 다시 시도하세요."
!endif
!ifdef LANG_SIMPCHINESE
  LangString DopeCloseFirst ${LANG_SIMPCHINESE} "dopeIPTV 正在运行，安装前必须将其关闭。现在关闭吗？正在播放的内容将停止。"
  LangString DopeStillOpen ${LANG_SIMPCHINESE} "dopeIPTV 仍在运行。请将其关闭后重试。"
!endif
!ifdef LANG_SWAHILI
  LangString DopeCloseFirst ${LANG_SWAHILI} "dopeIPTV iko wazi na lazima ifungwe kabla ya kusakinishwa. Ifunge sasa? Kinachocheza kitasimama."
  LangString DopeStillOpen ${LANG_SWAHILI} "dopeIPTV bado iko wazi. Ifunge, kisha ujaribu tena."
!endif
