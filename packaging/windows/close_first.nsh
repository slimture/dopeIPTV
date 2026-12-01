; What the installer says when dopeIPTV is open in the folder it installs
; into (dopeiptv.nsi, CloseBeforeInstalling): asked once, then told if it is
; still open, and when dopeiptv.exe is still held as it is to be replaced
; (DopeFree). Read as UTF-8 (!include /CHARSET=UTF8). A language this NSIS
; does not ship is left out, as dopeiptv.nsi's LANG macro leaves it out.

LangString DopeCloseFirst ${LANG_ENGLISH} "dopeIPTV is open and has to close before it can be installed. Close it now? Anything playing stops."
LangString DopeStillOpen ${LANG_ENGLISH} "dopeIPTV is still open. Close it, then try again."
LangString DopeStillHeld ${LANG_ENGLISH} "dopeIPTV is still running and cannot be replaced yet. Close it (in Task Manager, dopeiptv.exe, if no window shows) and try again, or cancel to keep the version you have."

!ifdef LANG_SWEDISH
  LangString DopeCloseFirst ${LANG_SWEDISH} "dopeIPTV är öppet och måste stängas innan det kan installeras. Stänga det nu? Det som spelas stoppas."
  LangString DopeStillOpen ${LANG_SWEDISH} "dopeIPTV är fortfarande öppet. Stäng det och försök sedan igen."
  LangString DopeStillHeld ${LANG_SWEDISH} "dopeIPTV körs fortfarande och kan inte ersättas än. Stäng det (i Aktivitetshanteraren, dopeiptv.exe, om inget fönster syns) och försök igen, eller avbryt för att behålla versionen du har."
!endif
!ifdef LANG_GERMAN
  LangString DopeCloseFirst ${LANG_GERMAN} "dopeIPTV ist geöffnet und muss geschlossen werden, bevor es installiert werden kann. Jetzt schließen? Die Wiedergabe wird beendet."
  LangString DopeStillOpen ${LANG_GERMAN} "dopeIPTV ist noch geöffnet. Schließe es und versuche es dann erneut."
  LangString DopeStillHeld ${LANG_GERMAN} "dopeIPTV läuft noch und kann noch nicht ersetzt werden. Schließe es (im Task-Manager, dopeiptv.exe, falls kein Fenster zu sehen ist) und versuche es erneut, oder brich ab, um deine jetzige Version zu behalten."
!endif
!ifdef LANG_FRENCH
  LangString DopeCloseFirst ${LANG_FRENCH} "dopeIPTV est ouvert et doit être fermé avant de pouvoir être installé. Le fermer maintenant ? La lecture en cours s'arrête."
  LangString DopeStillOpen ${LANG_FRENCH} "dopeIPTV est toujours ouvert. Fermez-le, puis réessayez."
  LangString DopeStillHeld ${LANG_FRENCH} "dopeIPTV est toujours en cours d'exécution et ne peut pas encore être remplacé. Fermez-le (dans le Gestionnaire des tâches, dopeiptv.exe, si aucune fenêtre n'est visible) et réessayez, ou annulez pour garder votre version actuelle."
!endif
!ifdef LANG_SPANISH
  LangString DopeCloseFirst ${LANG_SPANISH} "dopeIPTV está abierto y debe cerrarse antes de instalarlo. ¿Cerrarlo ahora? Lo que se esté reproduciendo se detendrá."
  LangString DopeStillOpen ${LANG_SPANISH} "dopeIPTV sigue abierto. Ciérralo y vuelve a intentarlo."
  LangString DopeStillHeld ${LANG_SPANISH} "dopeIPTV sigue en ejecución y todavía no se puede reemplazar. Ciérralo (en el Administrador de tareas, dopeiptv.exe, si no se ve ninguna ventana) y vuelve a intentarlo, o cancela para conservar la versión que tienes."
!endif
!ifdef LANG_ITALIAN
  LangString DopeCloseFirst ${LANG_ITALIAN} "dopeIPTV è aperto e deve essere chiuso prima di poterlo installare. Chiuderlo ora? La riproduzione in corso si interrompe."
  LangString DopeStillOpen ${LANG_ITALIAN} "dopeIPTV è ancora aperto. Chiudilo e riprova."
  LangString DopeStillHeld ${LANG_ITALIAN} "dopeIPTV è ancora in esecuzione e non può ancora essere sostituito. Chiudilo (in Gestione attività, dopeiptv.exe, se non si vede nessuna finestra) e riprova, oppure annulla per tenere la versione che hai."
!endif
!ifdef LANG_PORTUGUESEBR
  LangString DopeCloseFirst ${LANG_PORTUGUESEBR} "O dopeIPTV está aberto e precisa ser fechado antes de ser instalado. Fechar agora? O que estiver tocando será interrompido."
  LangString DopeStillOpen ${LANG_PORTUGUESEBR} "O dopeIPTV ainda está aberto. Feche-o e tente novamente."
  LangString DopeStillHeld ${LANG_PORTUGUESEBR} "O dopeIPTV ainda está em execução e não pode ser substituído agora. Feche-o (no Gerenciador de Tarefas, dopeiptv.exe, se nenhuma janela aparecer) e tente novamente, ou cancele para manter a versão que você tem."
!endif
!ifdef LANG_DUTCH
  LangString DopeCloseFirst ${LANG_DUTCH} "dopeIPTV is geopend en moet worden gesloten voordat het kan worden geïnstalleerd. Nu sluiten? Wat er wordt afgespeeld, stopt."
  LangString DopeStillOpen ${LANG_DUTCH} "dopeIPTV is nog geopend. Sluit het en probeer het opnieuw."
  LangString DopeStillHeld ${LANG_DUTCH} "dopeIPTV draait nog en kan nog niet worden vervangen. Sluit het (in Taakbeheer, dopeiptv.exe, als er geen venster te zien is) en probeer het opnieuw, of annuleer om je huidige versie te houden."
!endif
!ifdef LANG_POLISH
  LangString DopeCloseFirst ${LANG_POLISH} "dopeIPTV jest otwarty i musi zostać zamknięty przed instalacją. Zamknąć go teraz? Odtwarzanie zostanie zatrzymane."
  LangString DopeStillOpen ${LANG_POLISH} "dopeIPTV jest nadal otwarty. Zamknij go i spróbuj ponownie."
  LangString DopeStillHeld ${LANG_POLISH} "dopeIPTV nadal działa i nie można go jeszcze zastąpić. Zamknij go (w Menedżerze zadań, dopeiptv.exe, jeśli nie widać okna) i spróbuj ponownie albo anuluj, aby zachować obecną wersję."
!endif
!ifdef LANG_RUSSIAN
  LangString DopeCloseFirst ${LANG_RUSSIAN} "dopeIPTV открыт, и его нужно закрыть перед установкой. Закрыть сейчас? Воспроизведение будет остановлено."
  LangString DopeStillOpen ${LANG_RUSSIAN} "dopeIPTV всё ещё открыт. Закройте его и попробуйте снова."
  LangString DopeStillHeld ${LANG_RUSSIAN} "dopeIPTV всё ещё работает, и его пока нельзя заменить. Закройте его (в диспетчере задач, dopeiptv.exe, если окна не видно) и попробуйте снова или отмените, чтобы оставить текущую версию."
!endif
!ifdef LANG_UKRAINIAN
  LangString DopeCloseFirst ${LANG_UKRAINIAN} "dopeIPTV відкрито, і його потрібно закрити перед встановленням. Закрити зараз? Відтворення буде зупинено."
  LangString DopeStillOpen ${LANG_UKRAINIAN} "dopeIPTV досі відкрито. Закрийте його та спробуйте ще раз."
  LangString DopeStillHeld ${LANG_UKRAINIAN} "dopeIPTV досі працює, і його поки не можна замінити. Закрийте його (у диспетчері завдань, dopeiptv.exe, якщо вікна не видно) і спробуйте ще раз або скасуйте, щоб залишити поточну версію."
!endif
!ifdef LANG_CROATIAN
  LangString DopeCloseFirst ${LANG_CROATIAN} "dopeIPTV je otvoren i mora se zatvoriti prije instalacije. Zatvoriti ga sada? Reprodukcija će se zaustaviti."
  LangString DopeStillOpen ${LANG_CROATIAN} "dopeIPTV je još uvijek otvoren. Zatvori ga i pokušaj ponovno."
  LangString DopeStillHeld ${LANG_CROATIAN} "dopeIPTV još radi i zasad se ne može zamijeniti. Zatvori ga (u Upravitelju zadataka, dopeiptv.exe, ako se ne vidi prozor) i pokušaj ponovno ili odustani da zadržiš verziju koju imaš."
!endif
!ifdef LANG_SERBIANLATIN
  LangString DopeCloseFirst ${LANG_SERBIANLATIN} "dopeIPTV je otvoren i mora da se zatvori pre instalacije. Zatvoriti ga sada? Reprodukcija će se zaustaviti."
  LangString DopeStillOpen ${LANG_SERBIANLATIN} "dopeIPTV je i dalje otvoren. Zatvorite ga i pokušajte ponovo."
  LangString DopeStillHeld ${LANG_SERBIANLATIN} "dopeIPTV i dalje radi i zasad ne može da se zameni. Zatvorite ga (u Upravljaču zadacima, dopeiptv.exe, ako se ne vidi prozor) i pokušajte ponovo ili otkažite da biste zadržali verziju koju imate."
!endif
!ifdef LANG_GREEK
  LangString DopeCloseFirst ${LANG_GREEK} "Το dopeIPTV είναι ανοιχτό και πρέπει να κλείσει πριν εγκατασταθεί. Να κλείσει τώρα; Η αναπαραγωγή θα σταματήσει."
  LangString DopeStillOpen ${LANG_GREEK} "Το dopeIPTV είναι ακόμη ανοιχτό. Κλείστε το και δοκιμάστε ξανά."
  LangString DopeStillHeld ${LANG_GREEK} "Το dopeIPTV εκτελείται ακόμη και δεν μπορεί να αντικατασταθεί ακόμα. Κλείστε το (στη Διαχείριση εργασιών, dopeiptv.exe, αν δεν φαίνεται παράθυρο) και δοκιμάστε ξανά ή ακυρώστε για να κρατήσετε την έκδοση που έχετε."
!endif
!ifdef LANG_TURKISH
  LangString DopeCloseFirst ${LANG_TURKISH} "dopeIPTV açık ve yüklenmeden önce kapatılması gerekiyor. Şimdi kapatılsın mı? Oynatılan içerik durur."
  LangString DopeStillOpen ${LANG_TURKISH} "dopeIPTV hâlâ açık. Kapat ve yeniden dene."
  LangString DopeStillHeld ${LANG_TURKISH} "dopeIPTV hâlâ çalışıyor ve henüz değiştirilemiyor. Kapat (pencere görünmüyorsa Görev Yöneticisi'nden, dopeiptv.exe) ve yeniden dene ya da elindeki sürümü korumak için iptal et."
!endif
!ifdef LANG_ARABIC
  LangString DopeCloseFirst ${LANG_ARABIC} "dopeIPTV مفتوح ويجب إغلاقه قبل تثبيته. هل تريد إغلاقه الآن؟ سيتوقف ما يُعرض حاليًا."
  LangString DopeStillOpen ${LANG_ARABIC} "لا يزال dopeIPTV مفتوحًا. أغلقه ثم حاول مرة أخرى."
  LangString DopeStillHeld ${LANG_ARABIC} "لا يزال dopeIPTV قيد التشغيل ولا يمكن استبداله بعد. أغلقه (من إدارة المهام، dopeiptv.exe، إن لم تظهر نافذة) ثم حاول مرة أخرى، أو ألغِ للاحتفاظ بالإصدار الذي لديك."
!endif
!ifdef LANG_HEBREW
  LangString DopeCloseFirst ${LANG_HEBREW} "dopeIPTV פתוח ויש לסגור אותו לפני ההתקנה. לסגור אותו עכשיו? מה שמתנגן ייעצר."
  LangString DopeStillOpen ${LANG_HEBREW} "dopeIPTV עדיין פתוח. סגרו אותו ונסו שוב."
  LangString DopeStillHeld ${LANG_HEBREW} "dopeIPTV עדיין פועל ואי אפשר להחליף אותו עדיין. סגרו אותו (במנהל המשימות, dopeiptv.exe, אם לא רואים חלון) ונסו שוב, או בטלו כדי לשמור את הגרסה שיש לכם."
!endif
!ifdef LANG_FARSI
  LangString DopeCloseFirst ${LANG_FARSI} "dopeIPTV باز است و پیش از نصب باید بسته شود. اکنون بسته شود؟ پخش متوقف می‌شود."
  LangString DopeStillOpen ${LANG_FARSI} "dopeIPTV هنوز باز است. آن را ببندید و دوباره تلاش کنید."
  LangString DopeStillHeld ${LANG_FARSI} "dopeIPTV هنوز در حال اجراست و فعلاً نمی‌توان آن را جایگزین کرد. آن را ببندید (در Task Manager، dopeiptv.exe، اگر پنجره‌ای دیده نمی‌شود) و دوباره تلاش کنید، یا لغو کنید تا نسخهٔ فعلی بماند."
!endif
!ifdef LANG_HINDI
  LangString DopeCloseFirst ${LANG_HINDI} "dopeIPTV खुला है और इंस्टॉल करने से पहले इसे बंद करना होगा। इसे अभी बंद करें? जो चल रहा है वह रुक जाएगा।"
  LangString DopeStillOpen ${LANG_HINDI} "dopeIPTV अभी भी खुला है। इसे बंद करें, फिर दोबारा कोशिश करें।"
  LangString DopeStillHeld ${LANG_HINDI} "dopeIPTV अभी भी चल रहा है और इसे अभी बदला नहीं जा सकता। इसे बंद करें (कोई विंडो न दिखे तो कार्य प्रबंधक में, dopeiptv.exe) और फिर कोशिश करें, या अपना मौजूदा संस्करण रखने के लिए रद्द करें।"
!endif
!ifdef LANG_URDU
  LangString DopeCloseFirst ${LANG_URDU} "dopeIPTV کھلا ہے اور انسٹال کرنے سے پہلے اسے بند کرنا ضروری ہے۔ کیا اسے ابھی بند کریں؟ جو چل رہا ہے وہ رک جائے گا۔"
  LangString DopeStillOpen ${LANG_URDU} "dopeIPTV ابھی بھی کھلا ہے۔ اسے بند کریں، پھر دوبارہ کوشش کریں۔"
  LangString DopeStillHeld ${LANG_URDU} "dopeIPTV ابھی بھی چل رہا ہے اور اسے ابھی بدلا نہیں جا سکتا۔ اسے بند کریں (کوئی ونڈو نظر نہ آئے تو ٹاسک مینیجر میں، dopeiptv.exe) اور دوبارہ کوشش کریں، یا موجودہ ورژن رکھنے کے لیے منسوخ کریں۔"
!endif
!ifdef LANG_INDONESIAN
  LangString DopeCloseFirst ${LANG_INDONESIAN} "dopeIPTV sedang terbuka dan harus ditutup sebelum dapat dipasang. Tutup sekarang? Yang sedang diputar akan berhenti."
  LangString DopeStillOpen ${LANG_INDONESIAN} "dopeIPTV masih terbuka. Tutup, lalu coba lagi."
  LangString DopeStillHeld ${LANG_INDONESIAN} "dopeIPTV masih berjalan dan belum bisa diganti. Tutup (di Pengelola Tugas, dopeiptv.exe, jika tidak ada jendela yang terlihat) lalu coba lagi, atau batalkan untuk mempertahankan versi yang Anda miliki."
!endif
!ifdef LANG_VIETNAMESE
  LangString DopeCloseFirst ${LANG_VIETNAMESE} "dopeIPTV đang mở và cần được đóng trước khi cài đặt. Đóng ngay bây giờ? Nội dung đang phát sẽ dừng."
  LangString DopeStillOpen ${LANG_VIETNAMESE} "dopeIPTV vẫn đang mở. Hãy đóng nó rồi thử lại."
  LangString DopeStillHeld ${LANG_VIETNAMESE} "dopeIPTV vẫn đang chạy nên chưa thể thay thế. Hãy đóng nó (trong Trình quản lý Tác vụ, dopeiptv.exe, nếu không thấy cửa sổ nào) rồi thử lại, hoặc hủy để giữ phiên bản hiện có."
!endif
!ifdef LANG_THAI
  LangString DopeCloseFirst ${LANG_THAI} "dopeIPTV เปิดอยู่และต้องปิดก่อนจึงจะติดตั้งได้ ปิดเลยตอนนี้ไหม สิ่งที่กำลังเล่นอยู่จะหยุด"
  LangString DopeStillOpen ${LANG_THAI} "dopeIPTV ยังเปิดอยู่ ปิดแล้วลองอีกครั้ง"
  LangString DopeStillHeld ${LANG_THAI} "dopeIPTV ยังทำงานอยู่จึงยังแทนที่ไม่ได้ ปิดโปรแกรม (ในตัวจัดการงาน dopeiptv.exe หากไม่เห็นหน้าต่าง) แล้วลองอีกครั้ง หรือยกเลิกเพื่อใช้เวอร์ชันเดิมต่อ"
!endif
!ifdef LANG_JAPANESE
  LangString DopeCloseFirst ${LANG_JAPANESE} "dopeIPTV が開いています。インストールする前に閉じる必要があります。今すぐ閉じますか？再生中のものは停止します。"
  LangString DopeStillOpen ${LANG_JAPANESE} "dopeIPTV はまだ開いています。閉じてからもう一度お試しください。"
  LangString DopeStillHeld ${LANG_JAPANESE} "dopeIPTV はまだ実行中のため、まだ置き換えられません。終了してから (ウィンドウが見えない場合はタスク マネージャーで dopeiptv.exe を終了)、もう一度お試しください。キャンセルすると今のバージョンのままです。"
!endif
!ifdef LANG_KOREAN
  LangString DopeCloseFirst ${LANG_KOREAN} "dopeIPTV가 열려 있습니다. 설치하기 전에 닫아야 합니다. 지금 닫을까요? 재생 중인 항목이 중지됩니다."
  LangString DopeStillOpen ${LANG_KOREAN} "dopeIPTV가 아직 열려 있습니다. 닫은 후 다시 시도하세요."
  LangString DopeStillHeld ${LANG_KOREAN} "dopeIPTV가 아직 실행 중이라 아직 교체할 수 없습니다. 종료한 뒤(창이 보이지 않으면 작업 관리자에서 dopeiptv.exe) 다시 시도하거나, 지금 버전을 유지하려면 취소하세요."
!endif
!ifdef LANG_SIMPCHINESE
  LangString DopeCloseFirst ${LANG_SIMPCHINESE} "dopeIPTV 正在运行，安装前必须将其关闭。现在关闭吗？正在播放的内容将停止。"
  LangString DopeStillOpen ${LANG_SIMPCHINESE} "dopeIPTV 仍在运行。请将其关闭后重试。"
  LangString DopeStillHeld ${LANG_SIMPCHINESE} "dopeIPTV 仍在运行，暂时无法替换。请将其关闭（如果看不到窗口，请在任务管理器中结束 dopeiptv.exe）后重试，或取消以保留当前版本。"
!endif
!ifdef LANG_SWAHILI
  LangString DopeCloseFirst ${LANG_SWAHILI} "dopeIPTV iko wazi na lazima ifungwe kabla ya kusakinishwa. Ifunge sasa? Kinachocheza kitasimama."
  LangString DopeStillOpen ${LANG_SWAHILI} "dopeIPTV bado iko wazi. Ifunge, kisha ujaribu tena."
  LangString DopeStillHeld ${LANG_SWAHILI} "dopeIPTV bado inaendeshwa na haiwezi kubadilishwa bado. Ifunge (kwenye Kidhibiti Kazi, dopeiptv.exe, ikiwa hakuna dirisha linaloonekana) kisha ujaribu tena, au ghairi ili kubaki na toleo ulilonalo."
!endif
