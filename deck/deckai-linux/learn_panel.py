"""Settings -> Models -> Teach the rover: one page that records, waits for training and shows the result.

The page only draws tinyrover_learn.Learner's view and queues local taps; it never waits for anything. Buttons are
large because the other hand is on the car. models_panel holds the entry button and passes taps on; a tap counts only
from the Deck's own screen or built-in controller. Chinese texts use characters of the installed Home's caption
fonts (GB2312), the other languages those of its UI font (test_learn_panel checks both).
"""
from datetime import datetime
import math
from pathlib import Path
import threading
import time

import home_theme

# Sizes from home_theme's token table: 48 px controls (64 px for the one main button), card-radius tiles.
ENTRY = (1032, 164, 184, 48)            # the SSD button's place: free whenever the SSD is in use, as TinyRover needs
CLOSE = (1032, 164, 184, 48)
PAGE = (64, 222, 1152, 552)
GRID = (("FL", "F", "FR"), ("L", "STOP", "R"), ("BL", "B", "BR"))      # as on the CoreS3's own screen
CELL_W, CELL_H, CELL_X, CELL_Y, GAP = 250, 142, 80, 312, 12
SIDE_X, SIDE_W = 884, 316
UNDO = (SIDE_X, 604, SIDE_W, 64)
MAIN = (80, 604, 786, 64)               # the one large button of the other views
SECOND = (SIDE_X, 604, SIDE_W, 64)
MANAGE = (64, 164, 240, 48)             # the list of recorded places
LIST_Y, ROW_H, ROWS = 268, 62, 7
MORE = (80, 712, 240, 48)
DIAG_OPEN = (316, 164, 236, 48)         # the shadow results, a read-only sub-view
DIAG_RUN = (80, 676, 540, 64)
DIAG_ORDER = ("STOP", "F", "B", "L", "R", "FL", "FR", "BL", "BR")    # 停止, 前进 and 后退 always shown
DIAG_REFRESH = 1.0                      # at most one read of the log tails a second
STALE_SECONDS = 3                       # a log that has not grown for this long is expired (a run writes ~8/s)
RECENT_ROWS = 5                         # the predictions listed at a time, in seq order
HISTORY = 20000                         # predictions kept while the results are open (a 120 s run is ~1100)
OLDER, NEWER = (64, 168, 240, 46), (316, 168, 236, 46)     # the places of 管理录像 and 影子结果, not shown here
CONFIRM_SECONDS = 6
LIVE_OPEN = (568, 164, 448, 48)         # in the shadow results: the camera, live, with each frame's judgement
LIVE_PIC, LIVE_SCALE = (80, 284), 3     # the 160x120 thumbnail drawn 480x360
LIVE_X, LIVE_W = 588, 612               # the text beside it
LIVE_REFRESH = 0.2                      # at most five pictures a second are read and drawn
LIVE_GONE = 5                           # a record not rewritten for this long: the worker is not running
LIVE_RESTART = 10                       # at most one start of the worker this often while the view is open
LIVE_LEVELS, LIVE_RUNS = (16, 8, 4, 2), 4000    # grey levels, coarser until the picture is at most this many fills
WARN, MODELS_WARN = 4_000_000_000, 800_000_000     # the first is tinyrover_keep.WARN
SAME = {"sonar_close": "front_close", "link_lost": "link"}   # one sentence for both

STRINGS = {
    "learn_open": {"zh": "教小车", "en": "Teach rover", "fr": "Entraîner", "es": "Enseñar"},
    "learn_close": {"zh": "返回", "en": "Back", "fr": "Retour", "es": "Volver"},
    "learn_steps_record": {"zh": "【1 录制】  2 训练  3 结果", "en": "[1 Record]  2 Train  3 Result",
                           "fr": "[1 Filmer]  2 Entraîner  3 Résultat", "es": "[1 Grabar]  2 Entrenar  3 Resultado"},
    "learn_steps_training": {"zh": "1 录制  【2 训练】  3 结果", "en": "1 Record  [2 Train]  3 Result",
                             "fr": "1 Filmer  [2 Entraîner]  3 Résultat", "es": "1 Grabar  [2 Entrenar]  3 Resultado"},
    "learn_steps_result": {"zh": "1 录制  2 训练  【3 结果】", "en": "1 Record  2 Train  [3 Result]",
                           "fr": "1 Filmer  2 Entraîner  [3 Résultat]", "es": "1 Grabar  2 Entrenar  [3 Resultado]"},
    "learn_loading": {"zh": "正在读取…", "en": "Loading…", "fr": "Lecture…", "es": "Cargando…"},
    "learn_unavailable": {"zh": "现在用不了，进度还在", "en": "Not available now. Progress is kept",
                          "fr": "Indisponible. La progression est gardée", "es": "No disponible. El progreso se conserva"},
    # Record
    "learn_place": {"zh": "地点 {}/{}", "en": "Place {}/{}", "fr": "Lieu {}/{}", "es": "Lugar {}/{}"},
    "learn_kind_train": {"zh": "练习", "en": "practice", "fr": "exercice", "es": "práctica"},
    "learn_kind_eval": {"zh": "考试", "en": "test", "fr": "test", "es": "prueba"},
    "learn_go_first": {"zh": "把小车放到一个地方。马达电源保持断开，用手推",
                       "en": "Put the rover somewhere. Motor power stays off: you push it by hand",
                       "fr": "Posez le rover. Moteurs débranchés : vous le poussez à la main",
                       "es": "Coloca el rover. Motores sin corriente: lo empujas a mano"},
    "learn_go_next": {"zh": "换一个没录过的地方，再点开始。换地方很重要",
                      "en": "Move to a place not recorded before, then start. A new place matters",
                      "fr": "Allez dans un lieu jamais filmé, puis commencez. C'est important",
                      "es": "Ve a un lugar que no hayas grabado y empieza. Es importante"},
    "learn_go_how": {"zh": "点一个方向，看着倒数，往那边推 3 秒。每个方向一次，共 9 次",
                     "en": "Tap a direction, wait for the countdown, push that way for 3 seconds. Nine in all",
                     "fr": "Touchez une direction, attendez, poussez 3 secondes. Neuf en tout",
                     "es": "Toca una dirección, espera, empuja 3 segundos. Nueve en total"},
    "learn_go_tips": {"zh": "前面和后面 0.4 到 2 米内要有墙或箱子，手不要挡住镜头",
                      "en": "Keep a wall or box 0.4 to 2 m in front and behind; hands out of the picture",
                      "fr": "Un mur ou une boîte à 0,4-2 m devant et derrière ; mains hors de l'image",
                      "es": "Una pared o caja a 0,4-2 m delante y detrás; manos fuera de la imagen"},
    "learn_begin": {"zh": "开始录这个地点", "en": "Start this place", "fr": "Commencer ici", "es": "Empezar aquí"},
    "learn_STOP": {"zh": "停", "en": "Stop", "fr": "Stop", "es": "Parar"},
    "learn_F": {"zh": "前进", "en": "Forward", "fr": "Avant", "es": "Adelante"},
    "learn_B": {"zh": "后退", "en": "Back", "fr": "Arrière", "es": "Atrás"},
    "learn_L": {"zh": "左转", "en": "Left", "fr": "Gauche", "es": "Izquierda"},
    "learn_R": {"zh": "右转", "en": "Right", "fr": "Droite", "es": "Derecha"},
    "learn_FL": {"zh": "左前", "en": "Fwd left", "fr": "Av. gauche", "es": "Del. izq."},
    "learn_FR": {"zh": "右前", "en": "Fwd right", "fr": "Av. droite", "es": "Del. der."},
    "learn_BL": {"zh": "左后", "en": "Back left", "fr": "Arr. gauche", "es": "Atrás izq."},
    "learn_BR": {"zh": "右后", "en": "Back right", "fr": "Arr. droite", "es": "Atrás der."},
    "learn_done_mark": {"zh": "已录", "en": "done", "fr": "fait", "es": "hecho"},
    "learn_tap": {"zh": "点一个方向", "en": "Tap a direction", "fr": "Touchez une direction", "es": "Toca una dirección"},
    "learn_ready": {"zh": "准备：{}", "en": "Ready: {}", "fr": "Prêt : {}", "es": "Listo: {}"},
    "learn_push": {"zh": "现在推：{}", "en": "Push now: {}", "fr": "Poussez : {}", "es": "Empuja: {}"},
    "learn_still": {"zh": "现在不要动", "en": "Keep still now", "fr": "Ne bougez pas", "es": "No lo muevas"},
    "learn_save": {"zh": "正在保存…", "en": "Saving…", "fr": "Enregistrement…", "es": "Guardando…"},
    "learn_busy": {"zh": "请稍等…", "en": "One moment…", "fr": "Un instant…", "es": "Un momento…"},
    "learn_undo": {"zh": "撤销上一次", "en": "Undo last", "fr": "Annuler le dernier", "es": "Deshacer último"},
    "learn_said_saved": {"zh": "{}：已保存", "en": "{}: saved", "fr": "{} : enregistré", "es": "{}: guardado"},
    "learn_said_repeat": {"zh": "{}：请重录", "en": "{}: repeat", "fr": "{} : à refaire", "es": "{}: repite"},
    "learn_said_undone": {"zh": "已撤销", "en": "Undone", "fr": "Annulé", "es": "Deshecho"},
    "learn_said_approved": {"zh": "已批准", "en": "Approved", "fr": "Approuvé", "es": "Aprobado"},
    "learn_said_rolled_back": {"zh": "已退回", "en": "Rolled back", "fr": "Version précédente rétablie",
                               "es": "Versión anterior restaurada"},
    "learn_space_kept": {"zh": "训练录像 {}/5 GB，SSD 剩余 {}", "en": "Training clips {} of 5 GB, SSD free {}",
                         "fr": "Clips {} sur 5 Go, SSD libre {}", "es": "Clips {} de 5 GB, SSD libre {}"},
    "learn_space_left": {"zh": "，还能再录约 {} 轮", "en": ", room for about {} more passes",
                         "fr": ", place pour {} séries", "es": ", caben unas {} series más"},
    "learn_space_other": {"zh": "自动清理：空闲 {}，重录 {}，试看 {}；模型 {}", "en": "Cleaned up by itself: idle {}, repeats {}, tries {}; models {}",
                          "fr": "Nettoyage auto : repos {}, refaits {}, essais {} ; modèles {}",
                          "es": "Se limpia solo: reposo {}, repetidos {}, pruebas {}; modelos {}"},
    "learn_space_warn": {"zh": "训练录像快满了（5 GB）。它们不会自动删除，删哪些由你决定",
                         "en": "Training clips are almost at 5 GB. They are never deleted by themselves; you choose",
                         "fr": "Clips bientôt à 5 Go. Rien n'est supprimé sans vous", "es": "Los clips casi llegan a 5 GB. Tú decides qué borrar"},
    "learn_why_full": {"zh": "训练录像已到 5 GB，先不能再录。删哪些由你决定", "en": "Training clips reached 5 GB: no new ones until you choose what to delete",
                       "fr": "Clips à 5 Go : choisissez quoi supprimer avant de filmer", "es": "Los clips llegaron a 5 GB: elige qué borrar antes de grabar"},
    "learn_space_models": {"zh": "模型已接近 1 GB，程序不会自动删除模型", "en": "Models are close to 1 GB; they are not deleted by themselves",
                           "fr": "Modèles proches de 1 Go ; jamais supprimés seuls",
                           "es": "Los modelos se acercan a 1 GB; no se borran solos"},
    # The places the owner may delete
    "learn_manage": {"zh": "管理录像", "en": "Recordings", "fr": "Enregistrements", "es": "Grabaciones"},
    "learn_places": {"zh": "录过的地点：只能删练习地点，考试地点要留着", "en": "Recorded places: practice can be deleted, tests stay",
                     "fr": "Lieux : l'exercice peut partir, les tests restent", "es": "Lugares: se borra la práctica, las pruebas quedan"},
    "learn_place_row": {"zh": "{} · 第 {} 轮地点 {} · {} · {} 段 · {}", "en": "{} · pass {} place {} · {} · {} clips · {}",
                        "fr": "{} · série {} lieu {} · {} · {} clips · {}", "es": "{} · serie {} lugar {} · {} · {} clips · {}"},
    "learn_place_used": {"zh": " · 当前模型在用", "en": " · used by the current model", "fr": " · utilisé par le modèle actuel",
                         "es": " · lo usa el modelo actual"},
    "learn_delete": {"zh": "删除", "en": "Delete", "fr": "Supprimer", "es": "Borrar"},
    "learn_going": {"zh": "正在删除", "en": "Deleting", "fr": "Suppression", "es": "Borrando"},
    "learn_more": {"zh": "下一页", "en": "Next page", "fr": "Page suivante", "es": "Página siguiente"},
    "learn_no_places": {"zh": "还没有录像", "en": "No recordings yet", "fr": "Aucun enregistrement", "es": "Aún no hay grabaciones"},
    "learn_said_deleting": {"zh": "正在删除这个地点", "en": "Deleting this place", "fr": "Suppression du lieu", "es": "Borrando este lugar"},
    "learn_why_exam_stays": {"zh": "考试地点只有这一套，不能删", "en": "This is the only test set; it stays", "fr": "Seul jeu de test : il reste",
                             "es": "Es la única prueba; se queda"},
    "learn_why_two_stay": {"zh": "至少要留两个练习地点，请先再录两个", "en": "Two practice places must stay; record more first",
                           "fr": "Il faut garder deux lieux d'exercice", "es": "Deben quedar dos lugares de práctica"},
    "learn_why_in_training": {"zh": "正在训练，训练完再删", "en": "Training is running; delete afterwards", "fr": "Entraînement en cours ; après",
                              "es": "Está entrenando; borra después"},
    "learn_why_unfinished": {"zh": "这一轮还没录完，请先录完", "en": "This pass is not finished; finish it first", "fr": "Série non terminée : finissez-la",
                             "es": "Esta serie no está completa; termínala"},
    # Why a clip or a button gave nothing, and what to do
    "learn_why_front_silent": {"zh": "前面的测距传感器没有反应：请检查它的接线", "en": "The front distance sensor is silent: check its cable",
                               "fr": "Capteur avant muet : vérifiez son câble", "es": "El sensor delantero no responde: revisa su cable"},
    "learn_why_front_no_echo": {"zh": "前面太空，测不到距离：让车头对着 4 米内的墙或箱子",
                                "en": "Nothing to measure in front: face a wall or box within 4 m",
                                "fr": "Rien à mesurer devant : visez un mur à moins de 4 m",
                                "es": "Nada que medir delante: apunta a una pared a menos de 4 m"},
    "learn_why_front_close": {"zh": "前面太近：离开 40 厘米以上", "en": "Too close in front: leave over 40 cm",
                              "fr": "Trop près devant : laissez plus de 40 cm", "es": "Muy cerca delante: deja más de 40 cm"},
    "learn_why_rear_silent": {"zh": "后面的测距传感器没有反应：请检查它的接线", "en": "The rear distance sensor is silent: check its cable",
                              "fr": "Capteur arrière muet : vérifiez son câble", "es": "El sensor trasero no responde: revisa su cable"},
    "learn_why_rear_no_echo": {"zh": "后面太空，测不到距离：在车尾 2 米内放一个箱子",
                               "en": "Nothing to measure behind: put a box within 2 m behind",
                               "fr": "Rien à mesurer derrière : placez une boîte à moins de 2 m",
                               "es": "Nada que medir detrás: pon una caja a menos de 2 m"},
    "learn_why_rear_close": {"zh": "后面太近：离开 40 厘米以上", "en": "Too close behind: leave over 40 cm",
                             "fr": "Trop près derrière : laissez plus de 40 cm", "es": "Muy cerca detrás: deja más de 40 cm"},
    "learn_why_impact": {"zh": "小车晃得太厉害：放平，慢慢推", "en": "Too shaky: set it flat and push slowly",
                         "fr": "Trop secoué : posez-le à plat, poussez doucement",
                         "es": "Se movió demasiado: apóyalo y empuja despacio"},
    "learn_why_tilt": {"zh": "小车歪了：放平以后再录", "en": "The rover is tilted: set it flat", "fr": "Rover incliné : posez-le à plat",
                       "es": "El rover está inclinado: ponlo plano"},
    "learn_why_imu_lost": {"zh": "小车还没准备好：放平，不要动，等几秒", "en": "The rover is not ready: keep it flat and still for a few seconds",
                           "fr": "Rover pas prêt : laissez-le à plat sans bouger", "es": "Rover no listo: déjalo plano y quieto unos segundos"},
    "learn_why_stale": {"zh": "画面来得太慢：让 Deck 离小车近一点", "en": "Pictures arrive late: move the Deck closer",
                        "fr": "Images en retard : rapprochez le Deck", "es": "Imágenes con retraso: acerca el Deck"},
    "learn_why_frame_gap": {"zh": "画面断了一下：再录一次", "en": "The picture stopped for a moment: record again",
                            "fr": "L'image s'est arrêtée : recommencez", "es": "La imagen se cortó: graba otra vez"},
    "learn_why_car_button": {"zh": "不要按小车屏幕上的方向键", "en": "Do not press the buttons on the rover's screen",
                             "fr": "Ne touchez pas les boutons du rover", "es": "No pulses los botones del rover"},
    "learn_why_link": {"zh": "小车没有连上：等它自己连回来", "en": "Rover not connected: it comes back by itself",
                       "fr": "Rover déconnecté : il revient tout seul", "es": "Rover sin conexión: vuelve solo"},
    "learn_why_talk": {"zh": "正在对话：结束对话后再录", "en": "Talk is running: end it first",
                       "fr": "Conversation en cours : terminez-la d'abord", "es": "Hay una conversación: termínala antes"},
    "learn_why_context_wait": {"zh": "第一次准备，大约 1 分钟，只有这一次", "en": "Getting ready, about 1 minute, only this once",
                               "fr": "Préparation, environ 1 minute, une seule fois",
                               "es": "Preparando, 1 minuto aprox., solo esta vez"},
    "learn_why_context": {"zh": "录制设置文件不对，没有保存", "en": "The recording setup file is wrong; nothing saved",
                          "fr": "Fichier de réglage incorrect ; rien gardé", "es": "Archivo de ajustes incorrecto; nada guardado"},
    "learn_why_seal": {"zh": "这一段没有存好：再录一次", "en": "This clip was not stored: record again",
                       "fr": "Clip non enregistré : recommencez", "es": "El clip no se guardó: graba otra vez"},
    "learn_why_other_car": {"zh": "这不是之前录的那台小车", "en": "This is not the rover recorded before",
                            "fr": "Ce n'est pas le même rover", "es": "No es el mismo rover de antes"},
    "learn_why_space": {"zh": "SSD 空间不够，录像已停止", "en": "The SSD is full; recording stopped",
                        "fr": "SSD plein ; enregistrement arrêté", "es": "SSD lleno; grabación detenida"},
    "learn_why_not_real": {"zh": "这是模拟小车，不能用来训练", "en": "A simulated rover cannot be used for training",
                           "fr": "Rover simulé : inutilisable ici", "es": "Un rover simulado no sirve aquí"},
    "learn_why_local": {"zh": "请在 Deck 上点", "en": "Tap on the Deck itself", "fr": "Touchez le Deck lui-même",
                        "es": "Toca en el propio Deck"},
    "learn_why_failed": {"zh": "没有成功，请再试一次", "en": "That did not work, try again", "fr": "Échec, réessayez",
                         "es": "No funcionó, prueba otra vez"},
    # Training
    "learn_train_undo": {"zh": "全部录完了。马上开始训练，现在还可以撤销", "en": "All recorded. Training starts soon; you can still undo",
                         "fr": "Tout est filmé. L'entraînement va démarrer", "es": "Todo grabado. El entrenamiento empieza pronto"},
    "learn_train_power": {"zh": "全部录完了。请接上电源，就会自动训练", "en": "All recorded. Plug in power and training starts",
                          "fr": "Tout est filmé. Branchez le chargeur", "es": "Todo grabado. Conecta el cargador"},
    "learn_train_talk": {"zh": "对话结束后自动训练", "en": "Training starts after the talk",
                         "fr": "L'entraînement reprend après la conversation", "es": "Entrenará al acabar la conversación"},
    "learn_train_waiting": {"zh": "正在等 Deck 准备好，会自动训练", "en": "Waiting for the Deck; training starts by itself",
                            "fr": "En attente ; démarrage automatique", "es": "Esperando; empezará solo"},
    "learn_train_running": {"zh": "正在训练，不用操作，可以离开这一页", "en": "Training. Nothing to do; you can leave this page",
                            "fr": "Entraînement en cours. Vous pouvez quitter", "es": "Entrenando. Puedes salir de esta página"},
    "learn_train_refused": {"zh": "训练没有接受这些录像，需要检查", "en": "Training did not accept these videos; needs a check",
                            "fr": "Vidéos refusées par l'entraînement ; à vérifier",
                            "es": "El entrenamiento rechazó los vídeos; hay que revisar"},
    # Result
    "learn_result_improved": {"zh": "新版本更好", "en": "The new version is better", "fr": "La nouvelle version est meilleure",
                              "es": "La versión nueva es mejor"},
    "learn_result_tie_only": {"zh": "和以前一样好，保留旧版本", "en": "As good as before; the old version stays",
                              "fr": "Aussi bon qu'avant ; l'ancienne reste", "es": "Igual que antes; se queda la anterior"},
    "learn_result_no_improvement": {"zh": "还没有变好，再录一些会有帮助", "en": "Not better yet; more clips will help",
                                    "fr": "Pas encore mieux ; filmez-en plus", "es": "Aún no mejora; graba más"},
    "learn_score_old": {"zh": "旧地点：答对 {}/{}，以前最好 {}", "en": "Old place: {}/{} right, best before {}",
                        "fr": "Ancien lieu : {}/{} justes, avant {}", "es": "Lugar antiguo: {}/{} bien, antes {}"},
    "learn_score_new": {"zh": "新地点：答对 {}/{}，以前最好 {}", "en": "New place: {}/{} right, best before {}",
                        "fr": "Nouveau lieu : {}/{} justes, avant {}", "es": "Lugar nuevo: {}/{} bien, antes {}"},
    "learn_missed": {"zh": "该停没停：{} 次", "en": "Missed stops: {}", "fr": "Arrêts manqués : {}", "es": "Paradas falladas: {}"},
    "learn_shadow_none": {"zh": "下一步：点试看，慢慢推着小车走 2 分钟", "en": "Next: tap Try it, then push the rover slowly for 2 minutes",
                          "fr": "Ensuite : touchez Essayer, poussez doucement 2 minutes",
                          "es": "Ahora: toca Probar y empuja despacio 2 minutos"},
    "learn_shadow_running": {"zh": "正在试看，慢慢推小车。大约还有 {} 秒", "en": "Trying it: push slowly. About {} seconds left",
                             "fr": "Essai : poussez doucement. Encore {} secondes", "es": "Probando: empuja despacio. Quedan {} segundos"},
    "learn_shadow_clean": {"zh": "试看完成：看了 {} 次，每次约 {} 毫秒", "en": "Tried: {} looks, about {} ms each",
                           "fr": "Essai terminé : {} images, environ {} ms", "es": "Probado: {} imágenes, unos {} ms"},
    "learn_shadow_unclean": {"zh": "试看没有完成（画面断了），请再试一次", "en": "The try did not finish (picture lost). Try again",
                             "fr": "Essai interrompu (image perdue). Recommencez",
                             "es": "La prueba se cortó (sin imagen). Repite"},
    "learn_shadow": {"zh": "试看", "en": "Try it", "fr": "Essayer", "es": "Probar"},
    "learn_shadow_again": {"zh": "再试看一次", "en": "Try again", "fr": "Réessayer", "es": "Probar otra vez"},
    "learn_approve": {"zh": "批准这个版本", "en": "Approve", "fr": "Approuver", "es": "Aprobar"},
    "learn_rollback": {"zh": "退回上一版本", "en": "Roll back", "fr": "Version précédente", "es": "Versión anterior"},
    "learn_again": {"zh": "再录两个地点", "en": "Record 2 more places", "fr": "Filmer 2 autres lieux", "es": "Grabar 2 lugares más"},
    "learn_approved": {"zh": "已批准的就是这个版本", "en": "This version is approved", "fr": "Cette version est approuvée",
                       "es": "Esta versión está aprobada"},
    # Shadow results (tinyrover_shadow_order): diagnostic weights, read only
    "learn_diag_open": {"zh": "影子结果", "en": "Shadow results", "fr": "Résultats ombre", "es": "Resultados sombra"},
    "learn_diag_title": {"zh": "影子诊断 · 只看不动，小车不会动", "en": "Shadow check · watch only, the rover does not move",
                         "fr": "Test ombre · lecture seule, le rover ne bouge pas",
                         "es": "Prueba sombra · solo mira, el rover no se mueve"},
    "learn_diag_model": {"zh": "【诊断 / 未训练】诊断权重 / 非实车模型",
                         "en": "[Diagnostic / untrained] diagnostic weights, not a real-car model",
                         "fr": "[Diagnostic / non entraîné] poids de test, pas un vrai modèle",
                         "es": "[Diagnóstico / sin entrenar] pesos de prueba, no es un modelo real"},
    "learn_diag_model_other": {"zh": "模型：{}", "en": "Model: {}", "fr": "Modèle : {}", "es": "Modelo: {}"},
    "learn_diag_none": {"zh": "还没有影子诊断记录", "en": "No shadow check yet", "fr": "Pas encore de test ombre",
                        "es": "Aún no hay prueba sombra"},
    "learn_diag_live": {"zh": "{} · 帧 {}", "en": "{} · frame {}", "fr": "{} · image {}", "es": "{} · cuadro {}"},
    "learn_diag_tag_live": {"zh": "【实时】", "en": "[live]", "fr": "[direct]", "es": "[en vivo]"},
    "learn_diag_tag_expired": {"zh": "【已过期】", "en": "[expired]", "fr": "[expiré]", "es": "[caducado]"},
    "learn_diag_raw": {"zh": "原始首选：{} {}", "en": "Raw top choice: {} {}", "fr": "Premier choix brut : {} {}",
                       "es": "Primera opción bruta: {} {}"},
    "learn_diag_where": {"zh": "会话 {} · {}", "en": "session {} · {}", "fr": "session {} · {}", "es": "sesión {} · {}"},
    "learn_diag_row": {"zh": "帧 {} · {} · 原始 {} {} · {}", "en": "frame {} · {} · raw {} {} · {}",
                       "fr": "image {} · {} · brut {} {} · {}", "es": "cuadro {} · {} · bruto {} {} · {}"},
    "learn_diag_expired_ended": {"zh": "已过期：这一轮已结束，显示为停止", "en": "Expired: this run has ended, shown as Stop",
                                 "fr": "Expiré : ce test est fini, affiché Stop",
                                 "es": "Caducado: la prueba terminó, se muestra Parar"},
    "learn_diag_expired_quiet": {"zh": "已过期：{} 秒没有新数据，显示为停止", "en": "Expired: no new data for {} s, shown as Stop",
                                 "fr": "Expiré : rien de neuf depuis {} s, affiché Stop",
                                 "es": "Caducado: sin datos nuevos en {} s, se muestra Parar"},
    "learn_diag_expired_frame": {"zh": "已过期：画面断了或太旧，显示为停止", "en": "Expired: the picture stopped or is too old, shown as Stop",
                                 "fr": "Expiré : image coupée ou trop ancienne, affiché Stop",
                                 "es": "Caducado: imagen cortada o vieja, se muestra Parar"},
    "learn_diag_older": {"zh": "更早的帧", "en": "Earlier frames", "fr": "Images d'avant", "es": "Cuadros previos"},
    "learn_diag_newer": {"zh": "较新的帧", "en": "Later frames", "fr": "Images d'après", "es": "Cuadros siguientes"},
    "learn_diag_page": {"zh": "较早的帧：{} 到 {}，共 {} 帧", "en": "Earlier frames: {} to {}, {} in all",
                        "fr": "Images d'avant : {} à {}, {} en tout", "es": "Cuadros previos: {} a {}, {} en total"},
    "learn_diag_hash_ok": {"zh": "画面校验通过", "en": "Picture check passed", "fr": "Image vérifiée",
                           "es": "Imagen verificada"},
    "learn_diag_hash_bad": {"zh": "画面校验失败", "en": "Picture check failed", "fr": "Image non vérifiée",
                            "es": "Imagen no verificada"},
    "learn_diag_fallback": {"zh": "低置信，回退为停止", "en": "Low confidence: shown as Stop",
                            "fr": "Confiance faible : affiché Stop", "es": "Confianza baja: se muestra Parar"},
    "learn_diag_direct": {"zh": "置信够高，直接显示", "en": "Confident enough: shown as is",
                          "fr": "Confiance suffisante : affiché tel quel", "es": "Confianza suficiente: se muestra tal cual"},
    "learn_diag_running": {"zh": "正在运行：先静止读 30 秒，再看 2 分钟", "en": "Running: 30 s still read, then 2 min watch",
                           "fr": "En cours : 30 s immobile, puis 2 min", "es": "En curso: 30 s quieto, luego 2 min"},
    "learn_diag_counts": {"zh": "次数：{}", "en": "Counts: {}", "fr": "Nombre : {}", "es": "Veces: {}"},
    "learn_diag_raw_counts": {"zh": "原始首选：{}", "en": "Raw top choice: {}", "fr": "Premier choix brut : {}",
                              "es": "Primera opción bruta: {}"},
    "learn_diag_totals": {"zh": "共 {} 次 · 回退 {} · 校验失败 {} · 超时 {} · 每次约 {} 毫秒",
                          "en": "{} in all · fallbacks {} · check failed {} · late {} · about {} ms each",
                          "fr": "{} en tout · repli {} · échec contrôle {} · en retard {} · env. {} ms",
                          "es": "{} en total · repliegue {} · fallo control {} · tarde {} · unos {} ms"},
    "learn_diag_partial": {"zh": "本轮还没结束，次数在结束后显示", "en": "Not finished yet: counts show at the end",
                           "fr": "Pas fini : les nombres viendront à la fin", "es": "Sin terminar: las cifras al final"},
    "learn_diag_still": {"zh": "静止 {} 次读数：停住 {} · IMU 正常 {} · 倾斜 {} · 碰撞 {}",
                         "en": "Still, {} reads: stopped {} · IMU ok {} · tilt {} · crash {}",
                         "fr": "Immobile, {} relevés : arrêt {} · IMU ok {} · bascule {} · choc {}",
                         "es": "Quieto, {} lecturas: parado {} · IMU bien {} · vuelco {} · choque {}"},
    "learn_diag_tof": {"zh": "{} ToF：有效 {} · {} 毫米 · 最久 {} 毫秒", "en": "{} ToF: valid {} · {} mm · oldest {} ms",
                       "fr": "ToF {} : valide {} · {} mm · max {} ms", "es": "ToF {}: válido {} · {} mm · máx. {} ms"},
    "learn_diag_front": {"zh": "前", "en": "Front", "fr": "avant", "es": "delante"},
    "learn_diag_rear": {"zh": "后", "en": "Rear", "fr": "arrière", "es": "detrás"},
    "learn_diag_yes": {"zh": "是", "en": "yes", "fr": "oui", "es": "sí"},
    "learn_diag_no": {"zh": "否", "en": "no", "fr": "non", "es": "no"},
    "learn_diag_no_still": {"zh": "还没有静止读数", "en": "No still read yet", "fr": "Pas encore de relevé immobile",
                            "es": "Aún no hay lectura quieta"},
    "learn_diag_STOP": {"zh": "停止", "en": "Stop", "fr": "Stop", "es": "Parar"},
    "learn_diag_F": {"zh": "前进", "en": "Forward", "fr": "Avant", "es": "Adelante"},
    "learn_diag_B": {"zh": "后退", "en": "Back", "fr": "Arrière", "es": "Atrás"},
    "learn_diag_L": {"zh": "左转", "en": "Left", "fr": "Gauche", "es": "Izquierda"},
    "learn_diag_R": {"zh": "右转", "en": "Right", "fr": "Droite", "es": "Derecha"},
    "learn_diag_FL": {"zh": "前进左转", "en": "Fwd left", "fr": "Av. gauche", "es": "Del. izq."},
    "learn_diag_FR": {"zh": "前进右转", "en": "Fwd right", "fr": "Av. droite", "es": "Del. der."},
    "learn_diag_BL": {"zh": "后退左转", "en": "Back left", "fr": "Arr. gauche", "es": "Atrás izq."},
    "learn_diag_BR": {"zh": "后退右转", "en": "Back right", "fr": "Arr. droite", "es": "Atrás der."},
    "learn_diag_run": {"zh": "再跑一次影子诊断", "en": "Run the shadow check again", "fr": "Refaire le test ombre",
                       "es": "Repetir la prueba sombra"},
    "learn_said_diag_started": {"zh": "影子诊断已开始", "en": "Shadow check started", "fr": "Test ombre lancé",
                                "es": "Prueba sombra iniciada"},
    "learn_why_diag_running": {"zh": "影子诊断正在运行，稍后再看", "en": "The shadow check is running: look again soon",
                               "fr": "Le test ombre tourne : revenez bientôt", "es": "La prueba sombra está en curso"},
    "learn_why_diag_unsafe": {"zh": "没能确认遥控已关闭，所以不运行", "en": "Remote control not proven off, so it does not run",
                              "fr": "Commande à distance non prouvée coupée : pas de test",
                              "es": "Control remoto sin confirmar apagado: no se ejecuta"},
    # The live camera view (tinyrover_live): each frame with the model's judgement, read only
    "learn_live_open": {"zh": "实时画面", "en": "Live camera", "fr": "Caméra en direct", "es": "Cámara en vivo"},
    "learn_live_title": {"zh": "实时画面 · 每帧的模型判断 · 只看不动", "en": "Live camera · the model on each frame · watch only",
                         "fr": "Caméra en direct · le modèle à chaque image · lecture seule",
                         "es": "Cámara en vivo · el modelo en cada cuadro · solo mira"},
    "learn_live_shown": {"zh": "判断：{}", "en": "Decision: {}", "fr": "Décision : {}", "es": "Decisión: {}"},
    "learn_live_tag_live": {"zh": "【实时】", "en": "[LIVE]", "fr": "[DIRECT]", "es": "[EN VIVO]"},
    "learn_live_tag_stale": {"zh": "【画面过期】", "en": "[STALE]", "fr": "[PÉRIMÉ]", "es": "[CADUCADO]"},
    "learn_live_tag_offline": {"zh": "【离线】", "en": "[OFFLINE]", "fr": "[HORS LIGNE]", "es": "[SIN CONEXIÓN]"},
    "learn_live_raw": {"zh": "模型原始首选：{} · 置信 {}", "en": "Model's raw top choice: {} · confidence {}",
                       "fr": "Premier choix brut : {} · confiance {}", "es": "Primera opción bruta: {} · confianza {}"},
    "learn_live_frame": {"zh": "帧号 {} · 第 {} 帧 · 会话 {}", "en": "Frame {} · number {} · session {}",
                         "fr": "Image {} · rang {} · session {}", "es": "Cuadro {} · orden {} · sesión {}"},
    "learn_live_pass": {"zh": "过滤：通过，显示原始首选", "en": "Filter: passed, the raw choice is shown",
                        "fr": "Filtre : passé, choix brut affiché", "es": "Filtro: pasa, se muestra la opción bruta"},
    "learn_live_filter_low_conf": {"zh": "过滤：低于 {} 置信，显示为停止", "en": "Filter: below {} confidence, shown as Stop",
                                   "fr": "Filtre : confiance sous {}, affiché Stop",
                                   "es": "Filtro: confianza bajo {}, se muestra Parar"},
    "learn_live_filter_sensor_block": {"zh": "过滤：传感器不允许这个方向，显示为停止",
                                       "en": "Filter: the sensors do not allow it, shown as Stop",
                                       "fr": "Filtre : refusé par les capteurs, affiché Stop",
                                       "es": "Filtro: los sensores no lo permiten, se muestra Parar"},
    "learn_live_filter_sensor_unknown": {"zh": "过滤：传感器读数不全，显示为停止",
                                         "en": "Filter: sensor readings incomplete, shown as Stop",
                                         "fr": "Filtre : capteurs incomplets, affiché Stop",
                                         "es": "Filtro: lecturas incompletas, se muestra Parar"},
    "learn_live_filter_stale": {"zh": "画面过期：显示为停止，等新画面", "en": "Picture stale: shown as Stop until a new one",
                                "fr": "Image périmée : Stop jusqu'à la suivante",
                                "es": "Imagen caducada: Parar hasta una nueva"},
    "learn_live_filter_offline": {"zh": "取流中断：显示为停止，会自动重连", "en": "Stream cut: shown as Stop, it reconnects by itself",
                                  "fr": "Flux coupé : Stop, reconnexion automatique",
                                  "es": "Flujo cortado: Parar, se reconecta solo"},
    "learn_live_gone": {"zh": "实时程序没有运行：正在重新启动", "en": "The live reader is not running: starting it again",
                        "fr": "Le lecteur en direct ne tourne pas : relance",
                        "es": "El lector en vivo no funciona: se reinicia"},
    "learn_live_old": {"zh": "最后画面 {} 秒前", "en": "Last picture {} s ago", "fr": "Dernière image il y a {} s",
                       "es": "Última imagen hace {} s"},
    "learn_live_drops": {"zh": "中断 {} 次 · 已恢复 {} 次", "en": "Drops {} · recovered {}", "fr": "Coupures {} · reprises {}",
                         "es": "Cortes {} · recuperados {}"},
    "learn_live_weights": {"zh": "【诊断权重 / 非实车模型】权重 {}", "en": "[Diagnostic weights / not a real-car model] {}",
                           "fr": "[Poids de test / pas un vrai modèle] {}", "es": "[Pesos de prueba / no es un modelo real] {}"},
    "learn_live_weights_other": {"zh": "模型：{} · 权重 {}", "en": "Model: {} · weights {}", "fr": "Modèle : {} · poids {}",
                                 "es": "Modelo: {} · pesos {}"},
    "learn_live_no_picture": {"zh": "还没有画面", "en": "No picture yet", "fr": "Pas encore d'image", "es": "Aún sin imagen"},
    # which weights the live view judges with (tinyrover_live.Models): the approved model, else the diagnostic ones
    "learn_live_approved": {"zh": "【已批准模型】任务 {} · 权重 {}", "en": "[Approved model] job {} · weights {}",
                            "fr": "[Modèle validé] tâche {} · poids {}", "es": "[Modelo aprobado] tarea {} · pesos {}"},
    "learn_live_version": {"zh": "标签版本 {}（{} 个标签）· 第 {} 次审核 · {}",
                           "en": "Label version {} ({} labels) · review {} · {}",
                           "fr": "Version des étiquettes {} ({} étiquettes) · revue {} · {}",
                           "es": "Versión de etiquetas {} ({} etiquetas) · revisión {} · {}"},
    "learn_live_op_approve": {"zh": "批准", "en": "approved", "fr": "validé", "es": "aprobado"},
    "learn_live_op_rollback": {"zh": "回滚", "en": "rolled back", "fr": "annulé", "es": "revertido"},
    "learn_live_no_approved": {"zh": "【诊断权重 / 无已批准模型】权重 {}",
                               "en": "[Diagnostic weights / no approved model] {}",
                               "fr": "[Poids de test / aucun modèle validé] {}",
                               "es": "[Pesos de prueba / ningún modelo aprobado] {}"},
    "learn_live_rejected": {"zh": "已批准模型未加载：{} · 改用诊断权重",
                            "en": "Approved model not loaded: {} · diagnostic weights instead",
                            "fr": "Modèle validé non chargé : {} · poids de test à la place",
                            "es": "Modelo aprobado no cargado: {} · pesos de prueba en su lugar"},
    "learn_live_why_waiting_check": {"zh": "等待核对", "en": "waiting for the check", "fr": "vérification en attente",
                                     "es": "esperando la comprobación"},
    "learn_live_why_no_shadow_evidence": {"zh": "没有影子记录", "en": "no shadow record", "fr": "pas de test ombre",
                                          "es": "sin prueba sombra"},
    "learn_live_why_deck_check_failed": {"zh": "本机核对未通过", "en": "the Deck's check failed",
                                         "fr": "la vérification du Deck a échoué", "es": "la comprobación del Deck falló"},
    "learn_live_why_bundle_missing": {"zh": "权重文件缺失", "en": "weights file missing", "fr": "fichier de poids absent",
                                      "es": "falta el archivo de pesos"},
    "learn_live_why_sha_mismatch": {"zh": "权重校验不符", "en": "weights checksum mismatch",
                                    "fr": "somme de contrôle différente", "es": "suma de control distinta"},
    "learn_live_why_unreadable": {"zh": "权重无法读取", "en": "weights unreadable", "fr": "poids illisibles",
                                  "es": "pesos ilegibles"},
    "learn_live_why_wrong_shape": {"zh": "权重形状不对", "en": "wrong weights shape", "fr": "forme des poids incorrecte",
                                   "es": "forma de pesos incorrecta"},
    "learn_live_why_bundle_invalid": {"zh": "候选包无效", "en": "candidate bundle invalid", "fr": "paquet candidat invalide",
                                      "es": "paquete candidato no válido"},
    "learn_live_why_no_store": {"zh": "没有数据目录", "en": "no store", "fr": "pas de dossier de données",
                                "es": "sin carpeta de datos"},
    "learn_note": {"zh": "批准只是记录：小车不会自己动", "en": "Approval is a record only: the rover does not move by itself",
                   "fr": "Simple validation : le rover ne bouge pas tout seul",
                   "es": "Solo es un registro: el rover no se mueve solo"},
}
home_theme.STRINGS.update(STRINGS)      # the Home's say() looks here


def cells():
    return tuple(((CELL_X + c * (CELL_W + GAP), CELL_Y + r * (CELL_H + GAP), CELL_W, CELL_H), action)
                 for r, row in enumerate(GRID) for c, action in enumerate(row))


def size_text(n):
    if n is None:
        return "…"
    return f"{n / 1e9:.1f} GB" if n >= 1e8 else f"{n / 1e6:.0f} MB"


def age(shadow):
    """Seconds since the newest prediction's own t_utc; the log's file time only for a log without one."""
    return shadow.get("last_age") if shadow.get("last_age") is not None else shadow.get("age") or 0


def expired(shadow):
    """Why the newest prediction no longer stands (shown as 停止), or None while live: "ended" (summary written),
    "frame" (the newest frame event is not a prediction) or "quiet" (STALE_SECONDS old, by its own age)."""
    if shadow.get("summary"):
        return "ended"
    if shadow.get("event") not in (None, "prediction"):
        return "frame"
    if age(shadow) >= STALE_SECONDS:
        return "quiet"
    return None


def live_marker(live):
    """"live", "stale" or "offline" as the worker says, "gone" when it is not running (no record, an ended one or one
    not rewritten for LIVE_GONE seconds), "loading" before the first read."""
    if live.get("loading"):
        return "loading"
    meta = live.get("meta")
    if not meta or meta.get("ended") or live.get("age") is None or live["age"] >= LIVE_GONE:
        return "gone"
    return meta.get("status") if meta.get("status") in ("live", "stale", "offline") else "offline"


def picture_runs(pixels, w, h, levels):
    """[(x, y, length, grey), ...]: each row of a w*h grey picture cut where its grey, at `levels` levels, changes."""
    step = 256 // levels
    table = bytes(min(255, (v // step) * step + step // 2) for v in range(256))
    out = []
    for y in range(h):
        row = pixels[y * w:(y + 1) * w].translate(table)
        x = 0
        while x < w:
            v = row[x]
            end = x + 1
            while end < w and row[end] == v:
                end += 1
            out.append((x, y, end - x, v))
            x = end
    return out


def short(value, limit=12):
    return "-" if value is None else str(value)[:limit]


def percent(conf):
    try:
        return f"{100 * float(conf):.1f}%"
    except (TypeError, ValueError):
        return "-"


def clock(t_utc):
    """HH:MM:SS, the Deck's local time, of a log row's UTC stamp; "-" if it has none."""
    try:
        return datetime.fromisoformat(str(t_utc)).astimezone().strftime("%H:%M:%S")
    except (TypeError, ValueError, OverflowError, OSError):
        return "-"


def fill_in(text, *values):
    """`text` with each {} replaced in turn."""
    for value in values:
        text = text.replace("{}", str(value), 1)
    return text


def wrap(text, width, width_of, size=16):
    """Lines of `text` at most `width` pixels wide; Chinese breaks anywhere, other text at spaces."""
    lines, line = [], ""
    pieces = list(text) if any(ord(ch) > 0x2FF for ch in text if ch != "…") else [w + " " for w in text.split(" ")]
    for piece in pieces:
        if line and width_of((line + piece).rstrip(), size) > width:
            lines.append(line.rstrip())
            line = ""
        line += piece
    return lines + [line.rstrip()] if line.strip() else lines


class LearnPanel:
    def __init__(self, home, learner=None, mono=time.monotonic, diag_read=None, live_read=None, live_start=None):
        self.home, self.learner, self.mono = home, learner, mono
        self.diag_read = diag_read      # () -> tinyrover_shadow_order.latest(...); None: the real one, in a thread
        self.diag = None                # the shadow results on screen: None while closed, else the last snapshot
        self.diag_thread = None
        self.history, self.history_log, self.seen = [], None, set()    # every prediction of the run, oldest first
        self.window = None      # (start, end) row indexes of the page the owner went back to; None: the newest
        self.follow = None      # tinyrover_shadow_order.Follow of the run log while the results are open
        self.history_lock = threading.Lock()
        self.open = False
        self.armed = None       # (command, argument, deadline) after the first of two taps
        self.list = None        # the first row of the list of places, None while it is closed
        self.local = None       # until when "tap on the Deck itself" shows
        self.live = None        # the live camera view: None while closed, else the last read (tinyrover_live.read)
        self.live_read = live_read      # () -> tinyrover_live.read(...); None: the real one, in a thread
        self.live_start = live_start    # () -> None once started, else why; None: tinyrover_live.Starter
        self.live_thread, self.live_tried, self.live_why, self.live_runs = None, None, None, None
        self.live_published = None      # when the approved pointer was last written for the worker

    def show(self):
        if self.learner is None:
            import tinyrover_learn
            self.learner = tinyrover_learn.Learner(self.home)
        self.open, self.armed, self.local, self.list = True, None, None, None
        self.learner.enter()

    def leave(self):
        self.open, self.armed, self.list = False, None, None
        self.close_diag()
        if self.learner is not None:
            self.learner.want_places = False
            self.learner.leave()

    def countdown(self):
        clip = self.learner.clip
        return None if clip is None else (clip["action"], clip["stage"], max(1, math.ceil(clip["until"] - self.mono())))

    def key(self):
        if not self.open:
            return None
        return (repr(self.learner.view), self.countdown(), self.learner.busy, self.learner.last,
                self.armed and self.armed[:2], self.local is not None, self.list, repr(self.diag), len(self.history),
                self.window, self.live_key())

    def poll(self, now):
        """True when the screen must be drawn again. Never does any work itself."""
        if self.armed and now >= self.armed[2]:
            self.armed = None
        if self.local is not None and now >= self.local:
            self.local = None
        key = self.key()
        changed, self.shown = key != getattr(self, "shown", None), key
        return changed

    # ---- taps

    def buttons(self):
        """((box, (command, argument), label key), ...) of the view on screen, besides Back."""
        view, busy = self.learner.view, self.learner.busy
        if busy:
            return ()
        if self.live is not None:
            return ()
        if self.diag is not None:
            pages = (*(((OLDER, ("diag_older", None), "learn_diag_older"),) if self.older() else ()),
                     *(((NEWER, ("diag_newer", None), "learn_diag_newer"),) if self.window is not None else ()))
            pages += ((LIVE_OPEN, ("live", None), "learn_live_open"),)
            return pages if self.diag.get("running") else (*pages, (DIAG_RUN, ("diag_run", None), "learn_diag_run"))
        if self.list is not None:
            rows = tuple(((1000, LIST_Y + i * ROW_H + 7, 200, 48), ("delete", (p["pass"], p["slot"])), "learn_delete")
                         for i, p in enumerate(self.rows()) if p["kind"] == "train" and not p["going"])
            return (*rows, *(((MORE, ("more", None), "learn_more"),) if len(view.get("places") or ()) > ROWS else ()))
        undo = ((UNDO, ("undo", None), "learn_undo"),) if view.get("undo") else ()
        if view["phase"] == "record" and not view["open"]:
            return ((MAIN, ("begin", None), "learn_begin"), *undo)
        if view["phase"] == "record":
            grid = tuple((box, ("record", action), "learn_" + action) for box, action in cells())
            return (*(grid if view["link"] == "ok" else ()), *undo)
        if view["phase"] == "training":
            return undo
        if view["phase"] != "result":
            return ()
        job, shadow, review = view["ready"], view["shadow"]["state"], view["review"]
        if shadow == "running":
            return ()
        out = []
        if job and job != review:
            out.append((MAIN, ("approve", job), "learn_approve") if shadow == "clean" else
                       (MAIN, ("shadow", None), "learn_shadow" if shadow == "none" else "learn_shadow_again"))
        elif review:
            out.append((MAIN, ("rollback", review), "learn_rollback"))
        out.append((SECOND if out else MAIN, ("again", None), "learn_again"))
        return tuple(out)

    def rows(self):
        places = self.learner.view.get("places") or []
        return places[self.list:self.list + ROWS]

    def manage(self):
        """The way to the list: not in the middle of a place, where only the directions matter."""
        view = self.learner.view
        return self.list is None and self.diag is None and not self.learner.busy \
            and view["phase"] in ("record", "training", "result") and not view.get("open")

    def diag_entry(self):
        """The way to the shadow results: whenever the page is not in a place, a list or the results already."""
        return self.list is None and self.diag is None and not self.learner.busy \
            and not self.learner.view.get("open")

    def merge(self, snapshot):
        """Keep every prediction a read brings, once each, in the order the log has them: frames that came and went
        between two reads stay on the page. A new log (a new run) starts afresh."""
        shadow = (snapshot or {}).get("shadow") or {}
        with self.history_lock:
            if shadow.get("log") != self.history_log:
                self.history, self.history_log, self.window, self.seen = [], shadow.get("log"), None, set()
            for p in shadow.get("recent") or ():
                key = (p.get("session"), p.get("seq"))
                if key not in self.seen:
                    self.seen.add(key)
                    self.history.append(p)
            drop = len(self.history) - HISTORY
            if drop > 0:        # the oldest go; an anchored page keeps its rows
                del self.history[:drop]
                if self.window is not None:
                    self.window = (max(0, self.window[0] - drop), max(0, self.window[1] - drop))

    def listed_live(self):
        """Whether the newest page is listed below the head (not while the summary of an ended run is shown)."""
        return not ((self.diag or {}).get("shadow") or {}).get("summary")

    def page(self):
        """The predictions listed now, in seq order: the newest RECENT_ROWS, or the page the owner went back to. That
        page is held by row index, so frames that keep arriving never move it."""
        if self.window is None:
            return self.history[-RECENT_ROWS:]
        return self.history[self.window[0]:self.window[1]]

    def older(self):
        if self.window is None:
            return len(self.history) > (RECENT_ROWS if self.listed_live() else 0)
        return self.window[0] > 0

    def close_diag(self):
        self.close_live()
        self.diag = None
        with self.history_lock:
            self.history, self.history_log, self.window, self.seen = [], None, None, set()
            self.follow = None

    def open_diag(self):
        self.diag = {"loading": True}
        if self.diag_read is not None:
            snapshot = self.diag_read()
            self.merge(snapshot)
            self.diag = snapshot
            return
        if self.diag_thread is None or not self.diag_thread.is_alive():
            self.diag_thread = threading.Thread(target=self.diag_loop, daemon=True, name="learn-diag")
            self.diag_thread.start()

    def diag_step(self, root):
        """One read: the newest log tails for the head and the summary, and the run log's rows appended since the last
        read (tinyrover_shadow_order.Follow, from a byte offset, bounded), so every prediction of the run can be paged."""
        import tinyrover_shadow_order as O
        snapshot = O.latest(root)
        shadow = snapshot.get("shadow")
        if shadow and shadow.get("log"):
            follow = self.follow = self.follow or O.Follow()
            shadow["recent"] = follow.read(Path(root) / "logs" / shadow["log"])
        if self.diag is not None:
            self.merge(snapshot)
            if shadow:
                shadow["recent"] = ()       # kept in history; the snapshot on screen stays small
            self.diag = snapshot
        return snapshot

    def diag_loop(self):
        """Read at most once a second while the results are on screen; nothing else."""
        root = None
        while self.diag is not None and self.open:
            try:
                root = root or self.learner.store()
                self.diag_step(root)
            except Exception as exc:  # noqa: BLE001 - the page says so and reads again
                if self.diag is not None:
                    self.diag = {"error": type(exc).__name__}
            time.sleep(DIAG_REFRESH)

    # ---- the live camera view

    def live_key(self):
        live = self.live
        if live is None:
            return None
        meta = live.get("meta") or {}
        return (live_marker(live), meta.get("n"), meta.get("status"), meta.get("filter"), meta.get("stalls"),
                meta.get("recoveries"), self.live_why, int(live.get("age") or 0) if live_marker(live) != "live" else 0,
                meta.get("model_sha256"), meta.get("model_why"), meta.get("model_review_seq"))

    def open_live(self):
        self.live, self.live_tried, self.live_why, self.live_runs = {"loading": True}, None, None, None
        if self.live_read is not None:
            self.live_step(self.mono())
            return
        if self.live_thread is None or not self.live_thread.is_alive():
            self.live_thread = threading.Thread(target=self.live_loop, daemon=True, name="learn-live")
            self.live_thread.start()

    def close_live(self):
        self.live, self.live_runs = None, None

    def live_step(self, now):
        """One read of the worker's record (and the watch mark it waits for); the worker started again whenever its
        record is missing, ended or LIVE_GONE old, at most every LIVE_RESTART seconds. Never raises."""
        import tinyrover_live as L
        try:
            if self.live_read is None:
                L.touch(L.live_dir())
                if self.live_published is None or now - self.live_published >= L.POINTER_EVERY:
                    self.live_published = now       # approve and roll back reach the worker within seconds
                    L.publish(self.learner.store(), L.live_dir())
            snap = self.live_read() if self.live_read is not None else L.read(L.live_dir())
            if live_marker(snap) == "gone" and (self.live_tried is None or now - self.live_tried >= LIVE_RESTART):
                self.live_tried = now
                start = self.live_start or L.Starter(self.learner)
                self.live_why = start()
        except Exception as exc:  # noqa: BLE001 - the page says so and reads again
            snap, self.live_why = {"missing": True}, type(exc).__name__[:24]
        if self.live is not None:
            self.live = snap
        return snap

    def live_loop(self):
        while self.live is not None and self.open:
            self.live_step(self.mono())
            time.sleep(LIVE_REFRESH)

    def controls(self):
        """((box, action), ...) for models_panel's hit test and the gamepad's focus."""
        return ((CLOSE, ("learn", ("close", None))), *(((MANAGE, ("learn", ("list", None))),) if self.manage() else ()),
                *(((DIAG_OPEN, ("learn", ("diag", None))),) if self.diag_entry() else ()),
                *((box, ("learn", tap)) for box, tap, _label in self.buttons()))

    def act(self, tap, now, *, local=True):
        """One tap. Approving and rolling back need a second tap; nothing counts from a remote input."""
        command, argument = tap
        if not local:
            self.armed, self.local = None, now + CONFIRM_SECONDS
            return True
        self.local = None
        if command == "close" and self.live is not None:
            self.close_live()
            self.armed = None
            return True
        if command == "live":
            self.armed = None
            self.open_live()
            return True
        if command == "close" and self.diag is not None:
            self.close_diag()
            self.armed = None
            return True
        if command in ("diag_older", "diag_newer"):     # paging only: reads nothing, sends nothing
            self.armed = None
            n = len(self.history)
            if command == "diag_older" and self.older():
                start = (n - RECENT_ROWS if self.listed_live() else n) if self.window is None else self.window[0]
                self.window = (max(0, start - RECENT_ROWS), start)
            elif command == "diag_newer" and self.window is not None:
                end = self.window[1]
                self.window = (end, min(end + RECENT_ROWS, n)) if end < n else None
            return True
        if command == "diag":
            self.armed, self.list = None, None
            self.open_diag()
            return True
        if command == "diag_run":
            self.armed = None
            self.learner.ask("diag")
            return True
        if command == "close":
            if self.list is None:
                self.leave()
            else:
                self.list, self.armed, self.learner.want_places = None, None, False
            return True
        if command == "list":
            self.list, self.armed, self.learner.want_places = 0, None, True
            return True
        if command == "more":
            self.armed = None
            self.list = self.list + ROWS if self.list + ROWS < len(self.learner.view.get("places") or ()) else 0
            return True
        if command in ("approve", "rollback", "delete"):
            if not (self.armed and self.armed[:2] == tap and now < self.armed[2]):
                self.armed = (command, argument, now + CONFIRM_SECONDS)
                return True
        self.armed = None
        self.learner.ask(command, *(() if argument is None else (argument,)))
        return True

    # ---- drawing

    def said(self, say):
        """(text, colour) of the last command, or None."""
        if self.local is not None:
            return say("learn_why_local"), "red"
        if self.learner.last is None:
            return None
        ok, action, word = self.learner.last
        name = say("learn_" + action) if action else None
        if ok:
            return {"saved": (fill_in(say("learn_said_saved"), name), "green")}.get(
                word, (say("learn_said_" + word), "green") if "learn_said_" + word in STRINGS else None)
        word = SAME.get(word, word)
        why = say("learn_why_" + (word if "learn_why_" + word in STRINGS else "failed"))
        return (fill_in(say("learn_said_repeat"), name) + " · " + why if name else why), "red"

    def button(self, put, fill, say, width_of, c, box, label, strong=False, tone=None, mark=None, armed=False,
               danger=False):
        """One control through home_theme.button; a direction tile (tone or mark given) is drawn as a card."""
        x, y, w, h = box
        theme = home_theme.theme_of(c.get("ink"))
        p = home_theme.roles(theme)
        under = "chip" if y >= PAGE[1] else "card"
        if tone is None and mark is None and h <= home_theme.HEIGHT["primary"]:
            glyph = "back" if label == "learn_close" else None
            home_theme.button(fill, lambda tx, ty, text, size, color: put(tx, ty, text, size, color, 48), width_of, box,
                              say(label), theme=theme, role="primary" if strong else "secondary",
                              state="armed" if armed else "normal", danger=danger,
                              radius=home_theme.PILL if strong and box == MAIN else "control", under=under, names=c,
                              glyph=glyph, size=28 if h > home_theme.HEIGHT["standard"] and strong else 16)
            return
        fill_role = "accent" if strong else "card2"
        if strong:
            home_theme.shape(fill, x, y, w, h, home_theme.RADIUS["card"], p[fill_role], p[under])
        else:
            home_theme.outlined(fill, x, y, w, h, home_theme.RADIUS["card"], p[fill_role], p["line2"], p[under])
        ink, text = c["on_accent"] if strong else tone or c["ink"], say(label)
        size = 28 if h >= 100 and width_of(text, 28) <= w - 16 else 16
        put(x + max(4, (w - width_of(text, size)) // 2), y + (h - size) // 2 - (12 if mark else 0), text, size, ink, 48)
        if mark:
            put(x + max(4, (w - width_of(mark, 16)) // 2), y + h // 2 + 24, mark, 16, ink, 24)

    def lines(self, put, width_of, x, y, width, texts, step=30, size=16):
        """[(text, colour), ...] wrapped below each other; the y after them."""
        for text, tone in texts:
            for line in wrap(text, width, width_of, size):
                put(x, y, line, size, tone, 120)
                y += step
        return y

    def render(self, put, fill, say, width_of, c):
        view = self.learner.view
        phase = view["phase"]
        p = home_theme.roles(home_theme.theme_of(c.get("ink")))
        home_theme.shape(fill, *PAGE, home_theme.RADIUS["card"], p["chip"], p["card"])
        self.button(put, fill, say, width_of, c, CLOSE, "learn_close")
        if self.manage():
            self.button(put, fill, say, width_of, c, MANAGE, "learn_manage")
        if self.diag_entry():
            self.button(put, fill, say, width_of, c, DIAG_OPEN, "learn_diag_open")
        if self.live is not None:
            return self.render_live(put, fill, say, width_of, c)
        if self.diag is not None:
            return self.render_diag(put, fill, say, width_of, c)
        if self.list is not None:
            return self.render_list(put, fill, say, width_of, c, view)
        if phase in ("record", "training", "result"):
            put(560, 184, say("learn_steps_" + phase), 16, c["accent"], 60)
        if phase == "record" and view["open"]:
            self.render_grid(put, fill, say, width_of, c, view)
        elif phase == "record":
            self.render_begin(put, say, width_of, c, view)
        else:
            self.render_text(put, say, width_of, c, view)
        armed = self.armed and self.armed[:2]
        for box, tap, label in self.buttons():
            if tap[0] != "record":
                self.button(put, fill, say, width_of, c, box, "confirm" if armed == tap else label,
                            strong=box == MAIN and not armed, armed=armed == tap, danger=tap[0] == "rollback")
        if view.get("free") is not None:
            grid = phase == "record" and view["open"]
            for i, (text, tone) in enumerate(self.space(say, view)[:1 if grid else 3]):
                put(80, 232 if grid else 712 + 20 * i, text, 16, c[tone], 110)

    def render_list(self, put, fill, say, width_of, c, view):
        places = view.get("places")
        put(80, 240, say("learn_places"), 16, c["muted"], 80)
        if not places:
            put(80, LIST_Y + 20, say("learn_loading" if places is None else "learn_no_places"), 16, c["ink"], 60)
        for i, p in enumerate(self.rows()):
            y = LIST_Y + i * ROW_H
            day = time.strftime("%Y-%m-%d", time.localtime(p["at"]))
            text = fill_in(say("learn_place_row"), day, p["pass"], p["slot"] + 1, say("learn_kind_" + p["kind"]), p["clips"],
                           size_text(p["size"])) + (say("learn_place_used") if p["used"] else "")
            put(80, y + 18, text, 16, c["ink"], 110)
            if p["going"]:
                put(1010, y + 18, say("learn_going"), 16, c["muted"], 24)
        armed = self.armed and self.armed[:2]
        for box, tap, label in self.buttons():
            self.button(put, fill, say, width_of, c, box, "confirm" if armed == tap else label, armed=armed == tap,
                        danger=True)
        if self.learner.busy:
            put(340, 727, say("learn_busy"), 16, c["muted"], 40)
        elif said := self.said(say):
            put(340, 727, said[0], 16, c[said[1]], 100)

    def render_diag(self, put, fill, say, width_of, c):
        """The newest shadow-diag and still-diag logs: the last frame, then the summary. Read only."""
        import tinyrover_shadow_order as O
        d = self.diag or {}
        self.merge(d)
        put(80, 240, say("learn_diag_title"), 16, c["muted"], 80)
        shadow, still = d.get("shadow") or {}, d.get("still") or {}
        act = lambda a: say("learn_diag_" + a) if a in DIAG_ORDER else str(a)
        y = 280
        label = shadow.get("label")
        rows = [(say("learn_diag_model") if label in (None, O.LABEL) else fill_in(say("learn_diag_model_other"), label),
                 c["accent"])]
        last = shadow.get("last")
        if d.get("loading"):
            rows.append((say("learn_loading"), c["muted"]))
        elif d.get("error"):
            rows.append((say("learn_unavailable") + " · " + str(d["error"])[:30], c["red"]))
        elif not shadow:
            rows.append((say("learn_diag_none"), c["ink"]))
        summary = shadow.get("summary")
        if last:
            gone = expired(shadow)
            shown = "STOP" if gone or last.get("fallback") else last.get("action")
            head = fill_in(say("learn_diag_live"), act(shown), short(last.get("seq")))
            head += say("learn_diag_tag_expired" if gone else "learn_diag_tag_live")
            y = self.lines(put, width_of, 80, y, 1110, [(head, c["muted"] if gone else c["ink"])], 40, 28)
            if gone:
                rows.append((fill_in(say("learn_diag_expired_" + gone), int(age(shadow))), c["red"]))
            rows.append((fill_in(say("learn_diag_raw"), act(last.get("raw_top1")), percent(last.get("conf"))) + " · "
                         + say("learn_diag_fallback" if last.get("fallback") else "learn_diag_direct"), c["ink"]))
            rows.append((say("learn_diag_hash_ok" if last.get("hash_ok") else "learn_diag_hash_bad") + " · "
                         + fill_in(say("learn_diag_where"), short(last.get("session")), clock(last.get("t_utc"))),
                         c["green"] if last.get("hash_ok") else c["red"]))
            listed = self.page()
            if self.window is not None and listed:
                rows.append((fill_in(say("learn_diag_page"), short(listed[0].get("seq")), short(listed[-1].get("seq")),
                                     len(self.history)), c["accent"]))
            if not summary or self.window is not None:    # each prediction with its own frame, choice, raw top-1 and time
                for p in listed:
                    rows.append((fill_in(say("learn_diag_row"), short(p.get("seq")),
                                         act("STOP" if p.get("fallback") else p.get("action")), act(p.get("raw_top1")),
                                         percent(p.get("conf")), clock(p.get("t_utc"))), c["muted"]))
        if d.get("running"):
            rows.append((say("learn_diag_running"), c["accent"]))
        if summary and self.window is None:
            by, raw = summary.get("by_action") or {}, summary.get("by_raw_top1") or {}
            shown = lambda table: " · ".join(f"{act(a)} {table.get(a, 0)}" for a in DIAG_ORDER
                                             if a in ("STOP", "F", "B") or table.get(a))
            rows += [(fill_in(say("learn_diag_counts"), shown(by)), c["ink"]),
                     (fill_in(say("learn_diag_raw_counts"), shown(raw)), c["ink"]),
                     (fill_in(say("learn_diag_totals"), summary.get("predictions"), summary.get("fallbacks"),
                              summary.get("hash_mismatch"), summary.get("stale"),
                              round(summary.get("inference_p95_ms") or 0)), c["muted"])]
        elif last and self.window is None:
            rows.append((say("learn_diag_partial"), c["muted"]))
        s = still.get("summary") if self.window is None else None      # an earlier page: the frames only
        if s:
            yes = lambda flag: say("learn_diag_yes" if flag else "learn_diag_no")
            rows.append((fill_in(say("learn_diag_still"), s.get("rows"), yes(s.get("active_all_stop")),
                                 f"{s.get('imu_ready')}/{s.get('rows')}", s.get("tilt"), s.get("crash")), c["ink"]))
            for side in ("front", "rear"):
                t = s.get(side) or {}
                span = f"{t['mm_min']}-{t['mm_max']}" if t.get("mm_min") is not None else "-"
                rows.append((fill_in(say("learn_diag_tof"), say("learn_diag_" + side), f"{t.get('valid')}/{t.get('rows')}",
                                     span, t.get("age_ms_max") if t.get("age_ms_max") is not None else "-"), c["ink"]))
        elif shadow and self.window is None:
            rows.append((say("learn_diag_no_still"), c["muted"]))
        self.lines(put, width_of, 80, y, 1110, rows, 26)
        for box, tap, label in self.buttons():
            self.button(put, fill, say, width_of, c, box, label, strong=True)
        if self.learner.busy:
            put(640, 696, say("learn_busy"), 16, c["muted"], 40)
        elif said := self.said(say):
            self.lines(put, width_of, 640, 676, 560, [(said[0], c[said[1]])])

    def picture(self, fill, pixels, w, h, dim, key=None):
        """The grey thumbnail as runs of one grey (fill() is all the Home gives a panel), coarser levels until there
        are at most LIVE_RUNS of them. Dimmed while the picture is not live. The runs are kept per picture (key)."""
        key = (key, dim, w, h, len(pixels)) if key is not None else None
        if key is None or self.live_runs is None or self.live_runs[0] != key:
            for levels in LIVE_LEVELS:
                runs = picture_runs(pixels, w, h, levels)
                if len(runs) <= LIVE_RUNS:
                    break
            shade = (lambda v: v // 3) if dim else (lambda v: v)
            colours = {v: bytes((shade(v), shade(v), shade(v), 0)) for _x, _y, _n, v in runs}
            self.live_runs = (key, runs, colours)
        _key, runs, colours = self.live_runs
        x0, y0 = LIVE_PIC
        s = LIVE_SCALE
        for x, y, n, v in runs:
            fill(x0 + x * s, y0 + y * s, n * s, s, colours[v])
        return len(runs)

    def render_live(self, put, fill, say, width_of, c):
        """The camera picture, then for this frame: the filtered decision, the raw choice and its confidence, the frame
        number, the stale or offline mark and the diagnostic-weights mark. Read only."""
        live = self.live or {}
        meta = live.get("meta") or {}
        mark = live_marker(live)
        act = lambda a: say("learn_diag_" + a) if a in DIAG_ORDER else short(a)
        put(80, 240, say("learn_live_title"), 16, c["muted"], 80)
        x0, y0 = LIVE_PIC
        w, h = meta.get("w") or 160, meta.get("h") or 120
        pixels = live.get("pixels")
        if pixels:
            picture = meta.get("picture") or {}
            self.picture(fill, pixels, w, h, dim=mark != "live",
                         key=(meta.get("run"), picture.get("seq"), picture.get("session"), picture.get("wall")))
        else:
            fill(x0, y0, w * LIVE_SCALE, h * LIVE_SCALE, c["soft"])
            put(x0 + 20, y0 + 20, say("learn_loading" if live.get("loading") else "learn_live_no_picture"), 16,
                c["muted"], 40)
        tag = {"live": "learn_live_tag_live", "stale": "learn_live_tag_stale"}.get(mark, "learn_live_tag_offline")
        put(x0, y0 + h * LIVE_SCALE + 14, say(tag), 28, c["green"] if mark == "live" else c["red"], 24)
        shown = meta.get("shown") if mark == "live" else "STOP"
        y = self.lines(put, width_of, LIVE_X, y0, LIVE_W, [(fill_in(say("learn_live_shown"), act(shown or "STOP")),
                                                            c["ink"] if mark == "live" else c["muted"])], 40, 28)
        rows = []
        why = meta.get("filter") if mark == "live" else {"stale": "stale"}.get(mark, "offline")
        if why == "low_conf":
            rows.append((fill_in(say("learn_live_filter_low_conf"), percent(meta.get("confidence_threshold"))),
                         c["accent"]))
        elif why:
            rows.append((say("learn_live_filter_" + why), c["red"] if why in ("stale", "offline") else c["accent"]))
        else:
            rows.append((say("learn_live_pass"), c["green"]))
        if mark == "gone":
            rows.append((say("learn_live_gone"), c["red"]))
            if self.live_why:
                key = "learn_why_" + str(self.live_why)
                rows.append((say(key if key in STRINGS else "learn_why_failed"), c["red"]))
        if meta.get("raw_top1"):
            rows.append((fill_in(say("learn_live_raw"), act(meta.get("raw_top1")), percent(meta.get("conf"))), c["ink"]))
            rows.append((fill_in(say("learn_live_frame"), short(meta.get("seq")), short(meta.get("n")),
                                 short(meta.get("session"))), c["ink"]))
            rows.append((say("learn_diag_hash_ok" if meta.get("hash_ok") else "learn_diag_hash_bad"),
                         c["green"] if meta.get("hash_ok") else c["red"]))
        if mark != "live" and (meta.get("picture") or {}).get("wall") is not None:
            ago = max(0, int(time.time() - meta["picture"]["wall"]))
            rows.append((fill_in(say("learn_live_old"), ago), c["muted"]))
        if meta:
            rows.append((fill_in(say("learn_live_drops"), meta.get("stalls", 0), meta.get("recoveries", 0)), c["muted"]))
        rows.extend(self.live_model(say, meta, c))
        self.lines(put, width_of, LIVE_X, y + 6, LIVE_W, rows, 28)

    @staticmethod
    def live_model(say, meta, c):
        """[(text, colour)]: the approved model's job, weights and label version, or the diagnostic mark and why."""
        sha = short(meta.get("model_sha256"))
        if meta.get("model_kind") == "approved":
            op = meta.get("model_operation")
            op = say("learn_live_op_" + op) if op in ("approve", "rollback") else short(op)
            return [(fill_in(say("learn_live_approved"), short(meta.get("model_job")), sha), c["green"]),
                    (fill_in(say("learn_live_version"), short(meta.get("model_data_sha256")),
                             short(meta.get("model_labels")), short(meta.get("model_review_seq")), op), c["ink"])]
        why = meta.get("model_why")
        if why in (None, "no_store", "no_approved") or "learn_live_why_" + str(why) not in STRINGS:
            if why in (None, "no_store"):
                return [(fill_in(say("learn_live_weights"), sha), c["accent"])]
            return [(fill_in(say("learn_live_no_approved"), sha), c["accent"])]
        return [(fill_in(say("learn_live_weights"), sha), c["accent"]),
                (fill_in(say("learn_live_rejected"), say("learn_live_why_" + why)), c["red"])]

    @staticmethod
    def space(say, view):
        """[(text, colour)]: the clips that stay and what still fits, then the classes that are cleaned up."""
        use, passes = view["space"].get("use", {}), view["space"].get("passes")
        size = lambda kind: size_text((use.get(kind) or [0, None])[1])
        kept = fill_in(say("learn_space_kept"), size("accepted"), size_text(view["free"]))
        if passes is not None:
            kept += fill_in(say("learn_space_left"), passes)
        rows = [(kept, "muted")]
        if (use.get("accepted") or [0, 0])[1] >= WARN:
            rows.insert(0, (say("learn_space_warn"), "red"))
        if (use.get("models") or [0, 0])[1] >= MODELS_WARN:
            rows.append((say("learn_space_models"), "red"))
        return rows + [(fill_in(say("learn_space_other"), *map(size, ("bench", "repeat", "shadow", "models"))), "muted")]

    def title(self, say, view):
        return fill_in(say("learn_place"), view["slot"] + 1, view["slots"]) + " · " + say("learn_kind_" + view["kind"])

    def outcome(self, put, say, width_of, c, x, y, width):
        """The last answer: what happened in large letters, why in small ones."""
        said = self.said(say)
        if not said:
            return y
        head, _, why = said[0].partition(" · ")
        if why or said[1] == "green":
            y = self.lines(put, width_of, x, y, width, [(head, c[said[1]])], 38, 28)
        return self.lines(put, width_of, x, y, width, [(why or head, c[said[1]])]) if why or said[1] != "green" else y

    def render_begin(self, put, say, width_of, c, view):
        put(80, 246, self.title(say, view), 28, c["ink"], 48)
        first = view["number"] == 1 and view["slot"] == 0
        y = self.lines(put, width_of, 80, 306, 1110, [
            (say("learn_go_first" if first else "learn_go_next"), c["ink"]), (say("learn_go_how"), c["ink"]),
            (say("learn_go_tips"), c["ink"])], 36)
        if self.learner.busy:
            put(80, 620, say("learn_busy"), 28, c["muted"], 40)
        else:
            self.outcome(put, say, width_of, c, 80, y + 10, 1110)

    def render_grid(self, put, fill, say, width_of, c, view):
        clip, busy, link = self.countdown(), self.learner.busy, view["link"]
        head = self.title(say, view) + f" · {len(view['done'])}/9"
        put(80, 262, head, 28, c["ink"], 48)
        for box, action in cells():
            recorded = action in view["done"]
            off = busy or link != "ok" or action in view["blocked"]
            self.button(put, fill, say, width_of, c, box, "learn_" + action, strong=bool(clip) and clip[0] == action,
                        tone=c["muted"] if off else c["green"] if recorded else c["ink"],
                        mark=say("learn_done_mark") if recorded else None)
        y = 326
        if clip:
            action, stage, left = clip
            word = {"ready": "learn_ready", "save": "learn_save"}.get(stage, "learn_still" if action == "STOP" else "learn_push")
            text = fill_in(say(word), say("learn_" + action))
            y = self.lines(put, width_of, SIDE_X, y, SIDE_W, [(text, c["accent"])], 38, 28)
            if stage != "save":
                put(SIDE_X, y + 16, str(left), 44, c["green"] if stage == "push" else c["ink"], 4)
            return
        if busy:
            put(SIDE_X, y, say("learn_busy"), 16, c["muted"], 40)
            return
        y = self.outcome(put, say, width_of, c, SIDE_X, y, SIDE_W) + 14
        if link != "ok":
            why = "learn_why_" + link
            self.lines(put, width_of, SIDE_X, y, SIDE_W, [(say(why if why in STRINGS else "learn_why_failed"), c["accent"])])
        elif view["blocked"]:       # one reason at a time, the front first
            why = next(view["blocked"][a] for a in ("F", "FL", "FR", "B", "BL", "BR", "L", "R") if a in view["blocked"])
            why = "learn_why_" + SAME.get(why, why)
            self.lines(put, width_of, SIDE_X, y, SIDE_W, [(say(why if why in STRINGS else "learn_why_failed"), c["accent"])])
        else:
            put(SIDE_X, y, say("learn_tap"), 16, c["muted"], 40)

    def render_text(self, put, say, width_of, c, view):
        phase, rows = view["phase"], []
        if phase == "loading":
            rows = [(say("learn_loading"), c["muted"])]
        elif phase == "unavailable":
            rows = [(say("learn_unavailable") + " · " + view["why"], c["red"])]
        elif phase == "training":
            rows = [(say("learn_train_" + view["why"]), c["red"] if view["why"] == "refused" else c["ink"])]
        else:
            last, shadow, job = view["last"], view["shadow"], view["ready"]
            put(80, 246, say("learn_result_" + last["decision"]), 28, c["green"] if last["decision"] == "improved" else c["ink"], 60)
            rows = [(fill_in(say("learn_score_" + role), last[role]["now"], last[role]["n"], last[role]["best"]), c["ink"])
                    for role in ("old", "new")] + [(fill_in(say("learn_missed"), last["missed"]), c["ink"])]
            if job and job == view["review"]:
                rows.append((say("learn_approved"), c["green"]))
            elif job:
                values = {"running": (shadow.get("left"),),
                          "clean": (shadow.get("predictions"), round(shadow.get("p95") or 0))}.get(shadow["state"], ())
                rows.append((fill_in(say("learn_shadow_" + shadow["state"]), *values), c["accent"]))
            if job or view["review"]:
                rows.append((say("learn_note"), c["muted"]))
        y = self.lines(put, width_of, 80, 306 if phase == "result" else 262, 1110, rows, 36)
        if self.learner.busy:
            put(80, 620, say("learn_busy"), 28, c["muted"], 40)
        else:
            self.outcome(put, say, width_of, c, 80, y + 6, 1110)
