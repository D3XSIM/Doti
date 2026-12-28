"""Güvenlik kurallarının baktığı sözcüklerin Almanca, İspanyolca, Fransızca, Portekizce, Rusça ve Çincesi.

Program ve sitelerin dili Doti'ninkinden farklı olabilir; bu yüzden hepsine her zaman birlikte bakılır.
Türkçe ve İngilizceleri, neden arandıkları da yanlarında yazan kuralların içindedir (``desktop/rules.py``,
``browser/rules.py``). Desenler ``fold`` edilmiş yazıda aranır: işaretsizdir, Rusçada й yerine и, ё yerine е
yazılır. Çincede sözcükler bitişik yazıldığı için ``\\b`` kullanılmaz.
"""

from __future__ import annotations

import re

# Programların söylenebilecek adları; İngilizceleri de burada
CALCULATOR = (
    "calculator",
    "rechner",
    "taschenrechner",
    "calculadora",
    "calculatrice",
    "калькулятор",
    "计算器",
)
NOTEPAD = (
    "notepad",
    "editor",
    "windows-editor",
    "bloc de notas",
    "bloc-notes",
    "bloc notes",
    "bloc-note",
    "bloco de notas",
    "блокнот",
    "记事本",
)
EXPLORER = (
    "explorer", "file explorer", "windows-explorer", "datei-explorer", "explorador de archivos",
    "explorateur de fichiers", "explorateur", "explorateur windows",
    "explorador de arquivos", "проводник", "文件资源管理器", "资源管理器",
)  # fmt: skip
SETTINGS = (
    "settings", "windows settings", "einstellungen", "windows-einstellungen", "configuracion", "parametres",
    "parametres windows",
    "configuracoes", "configuracoes do windows", "параметры", "параметры windows", "设置", "windows 设置",
)  # fmt: skip
THIS_PC = (
    "this pc",
    "my computer",
    "dieser pc",
    "este equipo",
    "ce pc",
    "mon ordinateur",
    "este computador",
    "meu computador",
    "этот компьютер",
    "此电脑",
    "我的电脑",
    "计算机",
)
TASK_MANAGER = (
    "task manager", "taskmgr", "task-manager", "administrador de tareas", "gestionnaire des taches",
    "gestionnaire de taches",
    "gerenciador de tarefas", "диспетчер задач", "任务管理器",
)  # fmt: skip
CONTROL_PANELS = (
    "control panel", "systemsteuerung", "panel de control", "panneau de configuration", "painel de controle",
    "панель управления", "控制面板",
)  # fmt: skip
SYSTEM_INFORMATION = (
    "system information", "msinfo32", "systeminformationen", "informacion del sistema",
    "informations systeme", "informacoes do sistema", "сведения о системе", "系统信息",
)  # fmt: skip
ABOUT_WINDOWS = (
    "about windows", "winver", "info zu windows", "acerca de windows", "a propos de windows",
    "sobre o windows", "о windows", "关于 windows",
)  # fmt: skip
BROWSERS = (
    "browser",
    "internet",
    "web browser",
    "webbrowser",
    "internetbrowser",
    "standardbrowser",
    "navegador",
    "navigateur",
    "navigateur web",
    "navigateur internet",
    "браузер",
    "интернет",
    "浏览器",
)

PASSWORD = (
    r"|(?:pass|kenn)wort|\bzugangswort|\bgeheimzahl|sicherheitsschlussel|\bpin-code\b"
    r"|\bpin (?:eingeben|andern|bestatigen|festlegen|wiederholen)|\b(?:neuen?|aktuellen?|alten?) pin\b"
    r"|\b(?:einmal|bestatigungs|sicherheits|verifi(?:zierungs|kations)|pruf(?:ungs)?|anmelde|login|zugangs"
    r"|zugriffs|freischalt|aktivierungs|entsperr|wiederherstellungs|authenti(?:fizierungs|sierungs)"
    r"|sms)-?code"
    r"|\b(?:faktor|backup)-code|stellige[rn]? (?:\w+ )?code\b"
    r"|\bcode aus (?:der|deiner|ihrer) (?:sms|e-mail|app|nachricht)|\bwiederherstellungsschlussel"
    r"|\b(?:sms|m|i|push|photo|chip)-?tan\b|\btan(?:-nummer|-code| eingeben)"
    r"|\bcontrasena|(?<!palabra )(?<!s )\bclave\b"
    r"(?! (?:de busqueda|del? producto))"
    r"|\bcodigo de (?:un (?:solo )?uso|recuperac|activac|la aplicacion de autentic)|\bcodigo del autentic"
    r"|\b(?:pin|nip) (?:de (?:(?:la|tu|su) )?(?:tarjeta|seguridad|acceso|cajero)|dinamico)"
    r"|^(?:(?:tu|su) )?nip$|\btoken de seguridad|^firma electronica$"
    r"|\b(?:phrase|frase) (?:secret[ea]|de (?:passe|recuperation|contrasena|recuperacion|recuperacao))"
    r"|\bcode (?:confidentiel|personnel)|\bmots? de passe|\bsenha|\bpalavra-passe"
    r"|\bcodigo (?:de |do |por )?(?:verificac|seguran|segurid|confirmac|acces|acess|autentic|autorizac|sms"
    r"|uso unico|validac|login|token|aplicativo autentic|\d+ digitos)|^(?:i-?)?token$|^assinatura eletronica$"
    r"|\bcodigo (?:que (?:te |le )?(?:enviamos|hemos enviado)|recibido|recebido|enviado)"
    r"|\bcode (?:de |d['’])?(?:verification|securite|confirmation(?! de (?:commande|reservation))|validation"
    r"|authentification|acces|sms|activation|connexion|identification|autorisation|recuperation"
    r"|deverrouillage)"
    r"|\bcode (?:a \d+ chiffres|temporaire|envoye|3-?d ?secure)|\bmdp\b"
    r"|\bcles? (?:de (?:securite|recuperation)|secrete)\b"
    r"|\bcode (?:a usage unique|recu|secret)"
    r"|\bпарол|\b(?:пин|pin|смс|sms)-?код|\b(?:секретн|кодов)\w+ фраз"
    r"|\bкод\w* (?:подтвержд|проверк|безопасн|доступ|авториз|из (?:sms|смс))"
    r"|\b(?:пин|pin|смс|sms) код|^(?:новыи |текущии |введите |повторите )?пин$"
    r"|\bсекретн\w+ (?:слов|вопрос)|\bключ\w* (?:безопасност|восстановлен)"
    r"|\b(?:закрыт|приватн|секретн)\w+ ключ|\bсид-?фраз|\b(?:парольн|мнемоническ)\w+ фраз"
    r"|\bфраз\w+ восстановлен"
    r"|\bкод\w* (?:двухфакторн|аутенти|активац|восстановлен|подписи|из (?:письм|приложен|сообщен|push|пуш))"
    r"|\b(?:проверочн|секретн|резервн|\d-?значн|(?:четырех|пяти|шести)значн)\w* код"
    r"|\bкод, (?:которыи|отправленн|высланн)"
    r"|\bодноразов\w+ (?:код|пар)|\bкодово\w+ слов"
    r"|密码|口令|(?:验证|校验|动态|确认|授权|恢复|备用|一次性|安全|短信)代?码"
    r"|(?:恢复|安全|私有|api|访问) ?密[钥匙]"
    r"|私钥|访问令牌|助记词|恢复短语|密保|安全问题|(?:发送|收到)的(?:\d ?位)?代码"
    r"|\bpin ?码|(?:输入|新|当前|旧|确认|设置) ?pin\b"
)
BARE_CODE = (
    r"|^(?:bitte )?(?:den )?code eingeben$|^(?:bitte )?(?:geben sie|gib) (?:bitte )?den code ein$"
    r"|^(?:introdu[cz]|ingres|escrib|digit)\w+ (?:(?:el|tu|su) )?codigo$"
    r"|^(?:tape[rz]|indique[rz]|entre[rz]|saisi\w+) (?:(?:le|ce|votre) )?code$"
    r"|^(?:digit|insir|inser|inform|introdu[zc])\w+ (?:(?:o|seu) )?codigo(?: aqui| de \d+ digitos)?$"
    r"|^(?:введи|введите|ввести|укажите) код$|^(?:请)?输入代?码$"
)
# Hesaba girerken kullanılanlar; alan adında değil, cümle içinde aranır
LOGIN = (
    r"|\b(?:zugangs|anmelde|login)-?daten\b|\bidentifiants\b|\bcredencia(?:l|les|is)\b"
    r"|(?<!palabras )\bclaves\b(?! de (?:busqueda|exito))"
    r"|(?<!\w)пин(?:а|ом|у)?(?!\w)|\bлогин|\bучетн\w+ данн|口令|安全代?码|登录信息"
)
# Kodun parola değil indirim, davet ya da posta kodu olduğunu söyleyenler
OTHER_CODE = (
    r"|\b(?:rabatt|gutschein|aktions|geschenk|einladung|empfehlung|bonus|vorteils|klassen|kurs|filial"
    r"|artikel|bestell|meeting|postleit|plz\b|descuento|cupon|regalo"
    r"|referid|producto|remise|reduction|cadeau|parrain|produit|desconto|cupom|presente|convite|indicacao"
    r"|produto|скидк|купон|промокод|подар|приглаш|почтов|индекс|товар)"
    r"|\b(?:o|seu|do) cep\b"  # Türkçede cep telefonudur
    r"|优惠|折扣|礼品|邀请|邮政|邮编|推荐|商品"
)

CARD_NUMBER = (
    r"|\bkarten-?(?:nummer|nr\b)|\bkreditkarte|\bbankkarte|\bdebitkarte|\bec-?karte|\bgirokarte"
    r"|\btarjeta de (?:credito|debito)"
    r"|\b(?:numeros?|num\.?|nro\.?|no\.?|n\.o) de (?:(?:la|tu|su) )?tarjeta\b"
    r"(?! de (?:embarque|visita|regalo))"
    r"|\bcarte (?:bancaire|de credit|bleue)"
    r"|\bn(?:umeros?|[o°]\.?) ?(?:de )?(?:la |ma |votre )?(?:carte\b"
    r"(?! d(?:e (?:visite|fidelite|membre)|['’]identite))|cb\b)"
    r"|\bcartao de (?:credito|debito)|\b(?:numeros?|no|n\.o) d[eo] (?:seu )?cartao(?! de visita)"
    r"|\bномер\w* (?!дисконтн|бонусн|скидочн)(?:\w+ )?карт(?!\w* лояльн)|\bno карты"
    r"|\b(?:кредитн|банковск|дебетов)\w+ карт"
    r"|(?<!会员)(?<!礼品)(?<!购物)(?<!图书)卡号|信用卡|银行卡|借记卡|储蓄卡"
)
_CARD_EXPIRES = (
    r"|\bdate de (?:fin de )?validite\b|\bfin de validite\b"
    r"|\bablaufdatum|\bgultig bis|\bfecha de (?:caducidad|vencimiento|expiracion)"
    r"|\bvencimiento de la tarjeta|\bvalidade do cartao"
    r"|\bdata de validade|^validade\b(?! d)"
    r"|\bсрок\w* деиств\w+\b(?! (?:предложен|договор|акци|промокод))|^(?:карта )?деиствительна до"
    r"|(?<!证)(?<!证件)(?<!护照)(?<!券)有效期|到期日|^月份? ?/ ?年份?$"
)
# "AA/YY"; "GG/AA/YYYY" ise doğum günüdür
_CARD_MONTH = r"(?<!dd/)(?<!jj/)(?<!tt/)(?<!dd / )(?<!jj / )(?<!tt / )\bmm ?/ ?(?:aa(?:aa)?|jj(?:jj)?)\b"
CARD = CARD_NUMBER + _CARD_EXPIRES
PAYMENT = (
    CARD + r"|\b(?:karten)?pruf(?:nummer|ziffer)|\bkonto-?(?:nummer|nr\b)|\bbankleitzahl|\bblz\b"
    r"|\b(?:numeros?|num\.?|nro\.?|no\.?|n\.o) de (?:(?:la|tu|su) )?cuenta\b|\bcuenta bancaria\b"
    r"|^(?:cbu|cvu|clabe)\b"
    r"|\bcodigo de seguran\w+|\bcryptogramme|\bnumero (?:de|da) (?:(?:la|su|tu|sua) )?(?:cuenta|conta)\b"
    r"|\b(?:no|n\.o) da conta\b|\b(?:numero|n[o°]\.?) de compte\b(?! client)|^rib$|\brib bancaire"
    r"|\biban ?/ ?rib\b|\brib ?/ ?iban"
    r"|\bchave pix"
    r"|\bномер\w* (?:\w+ )?счета?\b(?!-)|\b(?:расчетн|лицев)\w+ счет|^бик$"
    r"|(?<!дд/)(?<!дд / )\bмм ?/ ?гг|\b(?:данные|реквизиты) карт|\b(?:держател|владел)\w+ карт"
    r"|\bимя на карте|\bоборот\w* карт|\bобратн\w+ сторон\w+ карт|" + _CARD_MONTH + r"|安全代?码"
    r"|(?:银行|[收付]款|对公)[账帐][号户]|持卡人|开户行|卡背面"
)

# "Abone ol": para harcatır, ama bir formun Enter ile basılan düğmesi değildir.
SUBSCRIBES = (
    r"|\babonnieren\b|\bsuscrib\w*|\bs['’]abonner\b|\babonnez-vous\b|\bsouscri(?:re|vez|s)\b"
    r"|\bm['’]abonner?\b|\bprendre un abonnement\b|\bподписаться\b(?! на (?:рассылк"
    r"|новост))"
    r"|(?<!取消)(?<!已)(?<!管理)(?<!我的)订阅(?!号|设置|管理|源|内容|列表)"
    r"|\bassin(?:ar|e)\b(?! (?:(?:o|os|um) )?(?:documento|contrato|pdf|aqui))"
)
SPENDS = (
    SUBSCRIBES + r"|\b(?:jetzt |sofort )?kaufen\b|(?:vor)?bestellen\b|\bbezahlen\b|^zahlen$|\bjetzt zahlen\b"
    r"|\b(?:kauf|zahlung|bestellung|buchung|reservierung|uberweisung|spende|abo|abonnement|mitgliedschaft"
    r"|wette) (?:abschlie(?:ß|ss)en|bestatigen|tatigen|freigeben|fortsetzen|aufgeben|absenden|abschicken"
    r"|ausfuhren|senden|starten|abgeben|platzieren)"
    r"|\bmit \S+(?: pay)? zahlen\b|\bguthaben aufladen|\bmitglied werden\b|\bjetzt upgraden\b"
    r"|\b(?:probe|test)(?:abo|phase|version|monat|zeitraum) starten"
    r"|\bzur kasse\b|\b(?:jetzt|verbindlich|kostenpflichtig) (?:buchen|reservieren|bestellen)\b"
    r"|\buberweis(?:en|ung (?:ausfuhren|senden|bestatigen))|\bgeld (?:senden|uberweisen)"
    r"|\bgebot (?:abgeben|bestatigen)|\bjetzt bieten\b|\bspenden\b"
    r"|(?<!como )(?<!onde )\bcomprar\b(?! por\b)|(?<!como )\bpagar\b(?! en tienda)"
    r"|\b(?:reserva|dona|ordena|renueva|ordenar|adquirir|renovar|alquilar|abonar) (?:ahora|ya)\b"
    r"|\bcompralo\b|\bcompra en 1\b|\bpaga con\b|^(?:reservar|pedir|encargar|adquirir|abonar|alquilar)$"
    r"|\bhaz (?:tu|un) pedido\b"
    r"|\b(?:proceder|continuar|ir|pasar) (?:al|a la|con el|con la|por) (?:pago|compra|caja)\b"
    r"|\b(?:efectuar|autorizar|terminar|realizar|hacer|enviar|confirmar) (?:(?:el|la|mi|un|una) )?(?:pedido"
    r"|compra|pago|transferencia|apuesta|puja|oferta)\b"
    r"|\bhaz una donacion|\b(?:retirar|ingresar|depositar|mandar) dinero\b"
    r"|\b(?:enviar|hacer|pagar con) (?:un )?bizum\b"
    r"|\brecargar (?:(?:el|la|mi|tu) )?(?:saldo|movil|celular)\b"
    r"|\b(?:iniciar|empezar|comenzar|inicia|empieza|comienza) (?:(?:el|la|mi|tu) )?(?:prueba"
    r"|periodo de prueba)"
    r"|\bprobar gratis\b"
    r"|\b(?:activar|renovar|contratar|confirmar) (?:(?:la|mi|tu) )?(?:suscripcion|membresia)\b"
    r"|\b(?:hazte|pasate a|obtener) premium\b"
    r"|\b(?:compra|pide|pedir|paga|contrata|contratar) (?:ahora|ya)\b"
    r"|\b(?:proceder|ir|pasar) (?:al pago|a caja)"
    r"|\b(?:realizar|finalizar|tramitar|confirmar|hacer|completar|enviar) (?:(?:el|la|mi|tu|un|una|o|a|meu"
    r"|sua) )?"
    r"(?:pedido|compra|pago|reserva|pagamento|encomenda)\b"
    r"|\breservar (?:ahora|ya|agora)\b|\b(?:enviar|transferir) (?:dinero|dinheiro)"
    r"|\btransferir\b(?! (?:(?:os|o|los|el) )?(?:arquivo|archivo|fichero|foto|dados|datos))"
    r"|\b(?:hacer|realizar) (?:una |la )?(?:transferencia|donacion)|\bpujar\b|\bapostar\b"
    r"|^donar$|\bdonar (?:ahora|ya|dinero|\d)"
    r"|\biniciar (?:la |mi )?prueba"
    r"|\b(?:fechar|fazer) (?:o )?(?:pedido|pagamento)|\b(?:enviar|fazer|pagar com) (?:um )?pix\b"
    r"|\bdar (?:um )?lance"
    r"|\b(?:compre|pague|reserve|contrate|contratar|adquira|doe|peca|pedir|aposte) (?:ja|agora)\b|^contratar$"
    r"|\b(?:ir|continuar|prosseguir|seguir) para (?:o )?(?:pagamento|caixa)\b"
    r"|\bgerar (?:(?:o|um) )?(?:codigo )?(?:boleto|pix)\b"
    r"|\b(?:concluir|efetuar|fechar|fazer|realizar|confirmar) (?:(?:o|a|um|uma|meu|minha) )?(?:pedido|compra"
    r"|pagamento|reserva|transferencia|recarga|aposta|lance)\b"
    r"|\bdoar\b|\bfazer (?:uma )?(?:transferencia|doacao)"
    r"|\b(?:iniciar|comecar) (?:o |meu )?(?:teste (?:gratis|gratuito)|periodo de (?:teste|avaliacao)"
    r"|avaliacao gratuita)"
    # Tek başına ya da kendi dilindeki bir sözcükle: "Payer ID" ve "Commander" İngilizcede başka şeydir
    r"|(?<!comment )(?<!^ou )(?<!pouvez )\bacheter\b|\bachetez\b|^payer$|\bpayer (?:maintenant|avec|par|en"
    r"|la|le|les|ma|mon|mes|votre|\d+)\b"
    r"|^commander$|\bcommander (?:maintenant|et payer|en ligne)|\bprecommander\b|^reserver$"
    r"|\b(?:passer|valider|confirmer|finaliser|terminer|regler) (?:(?:la|ma|le|mon|votre) |l['’])?"
    r"(?:commande|achats?|paiement|reservation|panier|abonnement|facture)"
    r"|\bproceder au paiement|\breserver maintenant|\benvoyer de l['’]argent"
    r"|\b(?:faire|effectuer|confirmer|valider) (?:(?:un|le) )?(?:don|virement)\b|\bencherir\b"
    r"|\bplacer une enchere"
    r"|\bj['’]achete\b|\bachat (?:immediat|express|rapide)\b|\bje (?:commande|reserve|donne|pa(?:ie|ye))\b"
    r"|\bje fais un don\b|\bpayez\b|\bcommandez (?:maintenant|ici)\b|\bcommander? avec obligation"
    r"|\bcommander en (?:un|1) clic|\b\w+er et (?:payer|regler)\b|\bpayer (?:via|et)\b|\bpayer \(?€? ?\d"
    r"|\b(?:passer|valider|confirmer|finaliser|terminer|regler|effectuer|envoyer|placer|renouveler)"
    r" (?:(?:la|ma|mes|le|les|mon|un|une|vos|votre) |l['’])?(?:commande|achats?|paiement|reglement"
    r"|reservation"
    r"|panier|abonnement|facture|enchere|pari|mise)\b(?! (?:a|en) (?:jour|page|forme)\b)"
    r"|\bproceder (?:au |a la |a l['’])(?:paiement|reglement|commande|achat)\b"
    r"|\b(?:passer|aller|acceder|continuer|poursuivre) (?:au|vers le) (?:paiement|reglement)\b"
    r"|\bfaire une (?:enchere|offre)\b|^donner$"
    r"|\b(?:commencer|demarrer|lancer|activer) (?:l['’]|mon |votre |un )?essai\b|\bessayer gratuitement\b"
    r"|^reservez\b|\breserver (?:et|un|une|mon|ma|votre)\b"
    r"|\brecharger (?:mon |votre |le )?(?:compte|solde|forfait)\b"
    r"|\bparier\b|\b(?:passer (?:a|au)|obtenir) (?:\w+ )?premium\b"
    r"|(?<!\bгде )(?<!\bкак )\bкупить\b|(?<!\bкак )\bзаказать\b(?! (?:обратныи )?звонок)|\bоплатить\b"
    r"|^к оплате$|\bпереити к (?:оплате|оформлению)|\bпродолжить (?:к )?оплат|\bподтверждаю заказ"
    r"|\bбыстрыи заказ|\bотправить (?:заказ|перевод|донат)|\bподтвердить перевод|\b(?:провести|внести) плат"
    r"|\bсделать пожертвован|\b(?:продлить|возобновить|активировать|подключить) (?:подписк|пробн|тариф)"
    r"|\bпопробовать бесплатно|\b(?:арендовать|выкупить)\b|\bвзять в аренду|\bпривязать карту"
    r"|\bоформить (?:кредит|рассрочк|доставк)"
    r"|\bпожертвовать\b|\bзабронировать\b|\bсделать (?:ставку|заказ)"
    r"|\bприобрести\b|\bзаплатить\b"
    r"|\b(?:оформить|подтвердить|разместить|завершить|совершить)"
    r" (?:заказ|предзаказ|подписк|покупк|оплат|плат|брон)\w*"
    r"|\b(?:перевести|отправить) (?:деньги|средства)|\bпополнить\b"
    r"|\bначать (?:пробн|бесплатн)"
    r"|(?<!如何)(?<!怎么)(?<!怎样)(?<!已)(?<!近)购买(?!记录|历史|须知|指南|说明|力|过|了|数量)|抢购|预购"
    r"|订购(?!记录|历史)|(?<!待)(?<!已)(?<!未)(?<!收)(?<!无法)(?<!不能)付款(?!方式|记录|码|成功|失败|时间"
    r"|说明)"
    r"|(?<!待)(?<!已)(?<!未)支付(?!宝|方式|记录|密码|设置|成功|失败|帮助|时间)"
    r"|结[算账](?!单|方式|记录|日)|下单|(?:提交|确认)订单|转账(?!记录)|汇款|充值(?!记录)|捐[款赠]|打赏|赞赏"
    r"|出价(?!记录)|竞拍|(?<!已)开通|续费|^预[订定]$|(?:立即|确认|马上)预[订定]|免费试用|(?:开始|领取"
    r"|立即)试用"
    r"|(?:加入|成为|升级)会员|立即升级|升级[到为至] ?(?:专业|高级|会员|premium|pro|plus|vip)"
    r"|提现(?!记录)|(?:发|塞进|塞钱进)红包|投注|下注|买单|(?:买入|卖出)(?!价)|(?:购|买|抢)票|^(?:立即|马上"
    r"|去)抢$"
    r"|(?:我要|立即|马上)买|(?:立即|确认)租[用赁]|(?:发起|参与|立即|去)[拼参][单团]|代扣|代付|先用后付"
    r"|(?:立即|确认|去|^)(?:还款|缴费)|投保|确认交易"
)
# Bir iş değil bir özellik anlatanlar: "Kapıda ödeme"
OFFER = r"|货到付款|在线支付|到店付款|(?:货到|扫码|分期)支付"

LASTING = (
    r"|\bloschen\b|\bentfernen\b|\bdeinstallier|\b(?:ab|ver)senden\b|\babschicken\b|\bzurucksetzen\b"
    r"|\bsenden(?= ?\(|$| an\b)"  # "Senden Önce Ben" Türkçedir
    r"|\bfreigeben\b|\bkundigen\b|\bwiderrufen\b|\b(?:termin|reservierung) absagen"
    r"|\b(?:abo|abonnement|mitgliedschaft|vertrag|konto) (?:beenden|deaktivieren)"
    r"|\bformatieren\b|\bteilen\b|\bveroffentlichen\b|\bverwerfen\b|\bnicht speichern\b|\bleeren\b"
    r"|\b(?:konto|abo|mitgliedschaft|vertrag) (?:schließen|schliessen|auflosen|kundigen)|\bstornieren\b"
    r"|\beliminar\b|\bborrar\b|\bquitar\b|\bdesinstal|\benviar\b|\brestablecer\b|\bformate?ar\b|\bcompartir\b"
    r"|\bpublicar\b|\bdescartar\b|\bno guardar\b|\bvaciar\b|\bsuprimir\b|\b(?:darse|darme|dar) de baja\b"
    r"|\b(?:cerrar|salir) sin guardar\b|\brestaurar (?:los )?valores predeterminados"
    r"|\banular (?:(?:la|el|mi|tu) )?(?:cuenta|pedido|compra|suscripcion|reserva|cita)"
    r"|\bcancelar (?:(?:la|el|mi|tu) )?(?:plan|membresia)\b|\bdesactivar (?:(?:la|mi|tu) )?cuenta\b"
    r"|\b(?:cancelar|cerrar|encerrar|fechar) (?:(?:la|el|mi|tu|o|a|minha|meu|sua) )?"
    r"(?:cuenta|conta|pedido|suscripcion|assinatura|reserva|cita|encomenda)"
    r"|\bsupprimer\b|\beffacer\b|\bretirer\b(?! (?:en|au) (?:magasin|point|drive))|\bdesinstaller\b"
    r"|\benvoyer\b|\breinitialiser\b|\bformater\b"
    r"|\bpartager\b|\bpublier\b|\bne pas enregistrer\b|\bvider\b|\bresilier\b"
    r"|\b(?:annuler|fermer|cloturer|desactiver) (?:(?:la|ma|le|mon|votre|cette|ce) |l['’])?(?:commande|compte"
    r"|abonnement|reservation|rendez-vous|inscription)\b|\bse (?:desabonner|desinscrire)\b"
    r"|\b(?:abandonner|ignorer) (?:les |mes )?modifications\b|\bsans enregistrer\b"
    r"|\b(?:retablir|restaurer) (?:les )?(?:parametres|valeurs)\b"
    r"|\bexcluir\b|\bapagar\b|^remover\b|\bredefinir\b|\b(?:com)?partilhar\b|\bnao (?:salvar|guardar)\b"
    r"|\besvaziar\b|\bdeletar\b|\bpostar\b|\bsem salvar\b|\bdesativar (?:a |minha )?conta\b"
    r"|\brestaurar (?:o |as |os |este )?(?:pc|computador|padroes|configurac)"
    r"|\bcancelar (?:(?:a|o|minha|meu) )?(?:compra|consulta|agendamento|plano|inscricao)\b"
    r"|\bудалить\b|\bстереть\b|\bотправить\b|\bсбросить\b(?! фильтр)|\bформатировать\b|\bподелиться\b"
    r"|\bопубликовать\b"
    r"|\bне сохранять\b|\bочистить (?:корзин|истори|данны|все)"
    r"|\b(?:переслать|разместить|отозвать|отписаться|деинсталлировать)\b"
    r"|\bдеактивировать (?:аккаунт|учетн)|\bотказаться от (?:заказ|подписк)|\bрасторгнуть"
    r"|\bпредоставить доступ|\bснять с публикации|\b(?:закрыть|выити) без сохранения"
    r"|\bвернуть компьютер в исходное|\bотменить (?:заказ|подписк|брон|запис)|\bзакрыть (?:счет|аккаунт)"
    r"|(?<!已)(?<!最近)删除(?!线)|移除|卸载|(?<!已)发送(?!时间)|重置(?!缩放|视图|筛选)|格式化|(?<!已)分享"
    r"|(?<!与我)共享(?!文件夹|对象)|(?<!已)发布(?!日期|时间|者|会|于|说明)|不保存|清空|(?:放弃|丢弃|舍弃)"
    r"|注销|销户"
    r"|发表(?!于|时间)|发帖|转发|群发|退订|(?:恢复|还原)(?:出厂|默认)|擦除|抹[掉除]|撤回|覆盖(?!范围|率)|粉碎"
    r"|退出群|解散|(?:停用|关闭|删除)[账帐][号户]|清除(?:所有|全部|浏览|历史)*(?:数据|记录)|全部清除"
    r"|取消(?:订单|订阅|预[订定]|预约|[账帐][号户])"
)
# Dosya Gezgini'nde: geri dönüşümsüz siler
DESTROYS = (
    r"|\bleeren\b|\bendgultig|\bdauerhaft|\bunwiderruflich|\bunwiederbringlich|\bformatieren\b|\bvaciar\b"
    r"|\bdar formato\b|\bde forma permanente|\bpermanentemente|\bdefinitiv(?:amente"
    r"|ement)"
    r"|\bde (?:facon|maniere) permanente\b|\bformate?ar\b|\bvider\b|\bformater\b|\besvaziar\b"
    r"|\bбез возможности восстановлен"
    r"|\bочистить\b|\bнавсегда\b|\bбезвозвратно|\bокончательно|\bформатировать\b|清空|永久|彻底|格式化"
)
FOR_GOOD = (
    r"|\bde (?:facon|maniere) permanente\b|\birreversible|\bpour toujours\b"
    r"|\bne (?:peut|peuvent|pourra|pourront) (?:pas |plus )?etre (?:annule|recupere|restaure)"
    r"|\bseront (?:definitivement )?perdue?s\b|\bne pourrez (?:pas|plus) (?:les |le |la )?recuperer\b"
    r"|\bunwiederbringlich|\bnicht (?:mehr )?(?:ruckgangig|wiederhergestellt|wiederherstell)"
    r"|\bdaten (?:\w+ )?gehen verloren"
    r"|\bendgultig|\bdauerhaft|\bunwiderruflich|\bformatier\w*.{0,200}\bgeloscht|\bpermanentemente"
    r"|\bdefinitiv(?:amente|ement)|\bde forma permanente|\bda\w* formato\b.{0,200}\b(?:borr|perd)"
    r"|\bformate\w*.{0,200}\bborr|\bformata\w*.{0,200}\b(?:effac|apag)"
    r"|\bpara s(?:em|iem)pre\b"
    r"|\bбез возможности восстановлен|\bнеобратим|\bнельзя (?:\w+ )?(?:отменить|восстановить)"
    r"|\b(?:отменить|восстановить)\b.{0,30}\bневозможно|\bне может быть отменен"
    r"|\bданные\b.{0,30}\b(?:потерян|утерян|удален|уничтожен)"
    r"|\bнавсегда\b|\bбезвозвратно|\bокончательно|\bформатирован\w*.{0,200}\b(?:удал|уничтож)"
    r"|永久(?!会员|许可|有效|免费)|彻底(?:删除|清除|移除|抹)|不可逆|数据.{0,8}丢失|格式化.{0,200}(?:删除"
    r"|清除)"
    r"|(?:无法|不可|不能)(?:再)?(?:撤[消销]|恢复(?!会话)|还原|找回)"
)
BIN = r"|papierkorb|papelera|corbeille|lixeira|reciclagem|корзин|回收站"
RUNS = (
    r"|\bausfuhren\b|\bals administrator\b|\binstallieren\b|\bzusammenfuhren\b"
    r"|\bejecutar\b|\bcomo administrador\b|\binstalar\b|\bcombinar\b|\b(?:im|en|no|dans le) terminal\b"
    r"|\bexecuter\b|\ben tant qu['’]administrateur|\binstaller\b|\bfusionner\b|\bexecutar\b|\bmesclar\b"
    r"|\bзапуст|\bзапуск|\bвыполнить\b|\bадминистратора\b|\bустановить\b|\bслияние\b|в терминале"
    r"|运行|以管理员|安装|合并|终端"
)
OPENS = {"offnen", "abrir", "ouvrir", "открыть", "打开"}
# Düğmenin adının başında aranır.
CANCELS = (
    r"|nein|abbrechen|(?:schließen|schliessen)(?! ohne)|cancelar|cerrar(?! sin)|fechar(?! sem)|non|nao"
    r"|annuler|fermer(?! sans)|нет|отмена|отменить"
    r"|закрыть(?! без)"
    r"|否|取消|关闭|关闭窗口|取消操作|返回|不了|不用了?|暂不|以后再说|稍后|保留"
)
ONLY_HELPS = (
    r"|durchsuchen|hilfe|examinar|ayuda|parcourir|aide|procurar|ajuda|обзор|справка|помощь"
    r"|浏览(?:文件夹)?|帮助"
)

COMMAND_FIELD = (
    r"|\beingabeaufforderung|\bbefehlszeile|\bkommandozeile|\bsimbolo del sistema|\blinea de comandos"
    r"|\bconsola\b"
    r"|\binvite de commandes?|\bligne de commandes?|\bprompt de comando|\blinha de comandos?"
    r"|\bкомандн\w+ строк|\bтерминал|\bконсол|命令提示符|命令行|终端|控制台"
)
RUN_DIALOGS = (
    "ausfuhren", "neuen task erstellen", "ejecutar", "crear nueva tarea", "crear una tarea nueva", "executer",
    "creer une tache", "creer une nouvelle tache", "executar", "criar nova tarefa", "criar uma nova tarefa",
    "выполнить", "создание задачи", "создать новую задачу", "运行", "新建任务",
)  # fmt: skip
SEARCH_FIELD = (
    r"|\bsuch(?:e|begriff|feld|wort)|(?<!be)(?<!ver)suche\b|\bdurchsuchen\b|\bbuscar|\bbuscador\b"
    r"|\bbusqueda|\brecherche"
    r"|\bchercher|\bpesquis|\bbusca(?:ndo)?\b|\bbusque"
    r"|\bprocur(?:a|e|ar|ando)\b|\bпоиск|\bискать|\bищете\b|\bищу\b|\bнаити"
    r"|搜|查找|检索"
)
ADDRESS = r"|\badress|\bdireccion|\bendereco|\bадрес|地址"
ADDRESS_BAR = (
    r"|\badressleiste|\bbarra de (?:direccion|endereco)|\bbarre d['’]adresse|\bадресн\w+ строк"
    r"|\bстрок\w+ адрес|地址栏"
)
FILE_NAME = (
    r"|\bdateiname|\bnombre (?:de|del) (?:archivo|fichero)|\bnom (?:du|de) fichier"
    r"|\bnome do (?:arquivo|ficheiro)|^(?:nombre|nome) ?:?$|\bимя фаила|文件名"
)
FOLDER = r"|\bordner\b|\bcarpeta\b|\bdossier\b|\bpasta\b|\bпапк|文件夹"
PICKS_FOLDER = (
    r"|(?:ordner|verzeichnis) (?:aus)?wahlen|seleccionar carpeta|(?:selectionne[rz]|choisi(?:r"
    r"|ssez)) (?:un |le )?dossier"
    r"|selecionar pasta"
    r"|выб\w+ папк|选择文件夹"
)
UPLOADS = (
    r"|\b(?:offnen|hochladen|auswahlen|durchsuchen|einfugen|anhangen|hinzufugen|importieren|datei wahlen"
    r"|abrir|subir|cargar|seleccionar|elegir|examinar"
    r"|adjuntar|anadir|agregar|insertar|ouvrir|importer|choisir|selectionner|parcourir|joindre|ajouter"
    r"|charger|televerser|attacher|inserer|carregar"
    r"|enviar|escolher|selecionar"
    r"|procurar|inserir|anexar|adicionar|importar|открыть|загрузить|выбрать|обзор|вставить|добавить|выберите"
    r"|прикрепить|вложить|импорт|импортировать)\b"
    r"|打开|上传|选择|浏览|插入|添加"
)

# Geri alınabilir ama yanındaki kayda işleyen düğmeler
DECIDES = (
    r"|\b(?:bestatig|annehm|akzept|ablehn|stornier|abbrech|blockier|archivier|verschieb|melden|gefallt|folgen"
    r"|genehmig|zustimm|zuruckweis|freigeb|zusagen|absagen|sperren|entfolg|widerruf"
    r"|bewert|confirma|acept|aceit|rechaz|rejeit|recus|cancela|bloque|arquiv|mover\b|denunci|me gusta|curtir"
    r"|aprova|reprova|negar\b|concordo"
    r"|aprobar|archivar|autorizar|denegar|calificar|puntuar|seguir|valora|avalia|confirme|accepte|refuse"
    r"|valide[rz]?\b|approuve|rejete|autorise|decline"
    r"|annule|archive|deplace|signale|aime|suivre|подтверд"
    r"|приня|отклон|отмен|заблокир|архив|перемест|пожал|нрав|подпис|оцен|одобр|соглас|отказ|разреш|запре)"
    r"|确认|接受|同意|拒绝|取消|屏蔽|拉黑|归档|移动|举报|点赞|喜欢|关注|评分"
)
# Okunan yazının bir düğmeye basılmasını istemesi; sözcük başı ve sonu ``provenance`` içinde bağlanır.
PRESSES = (
    r"|(?:klick|druck|tipp|pulsa|puls[ae]|presion|toca|cliqu|appuy|touche|pression|aperte|нажм|нажат|нажим"
    r"|кликн|щелкн|жми|косн|тапн|clica|pincha|oprim)\w*|clic|haz clic|haga clic|toque"
)
PRESSES_JOINED = r"点击|点一下|单击|双击|按下|轻触|选择"
HERE = (
    r"|\b(?:dies\w*|aktuell\w*) projekt\b|\b(?:dies\w*|aktuell\w*|projekt\w*) (?:ordner|verzeichnis)"
    r"|\b(?:projekt|arbeits)(?:ordner|verzeichnis)"
    r"|\besta carpeta|\bcarpeta (?:actual|de trabajo|del proyecto)|\b[nd]?este (?:proyecto|projeto|directorio"
    r"|diretorio)|\bdiretorio (?:atual|de trabalho|do projeto)"
    r"|\b[nd]?es[ts]a pasta|\bpasta (?:atual|de trabalho|do projeto)"
    r"|\bce (?:dossier|projet|repertoire)|\b(?:dossier|repertoire) (?:actuel|courant|de travail|du projet)"
    r"|\bdossier en cours"
    r"|\b(?:эт|текущ|рабоч)\w+ (?:папк|каталог|директори)|\bпапк\w* проекта|\bсюда\b"
    r"|\bв (?:этот |мои |наш )?проекте?\b"
    r"|(?:当前|这个|此|本|工作|项目) ?(?:文件夹|目录)"
)
HOME = (
    r"|\bbenutzer(?:ordner|verzeichnis|profil)|\bhome-?(?:verzeichnis|ordner)|\bpersonliche\w* ordner"
    r"|\bcarpeta (?:personal|de usuario)|\b(?:dossier|repertoire) (?:personnel|utilisateur)"
    r"|\bdossier de l['’]utilisateur"
    r"|\bpasta (?:pessoal|do usuario|de usuario)|\bдомашн\w+ (?:папк|каталог)|主目录|主文件夹|用户文件夹"
    r"|个人文件夹"
)
# "Belgeyi sil" diyen, belge.docx'in adını vermiş sayılmaz.
GENERIC = (
    r"|(?:documents?|files?|folders?|images?|pictures?|photos?|musics?|downloads?|desktops?|delete|create"
    r"|send"
    r"|datei(?:en)?|ordner|dokumente?|bild(?:er)?|musik|losche?n?|archivos?|carpetas?|documentos?"
    r"|imagen(?:es)?"
    r"|musicas?|descargas?|eliminar|fichiers?|dossiers?|telechargements?|bureaux?|musiques?|supprimer"
    r"|arquivos?|imagens?"
    r"|excluir|apagar|фаил\w{0,3}|папк\w{0,3}|документ\w{0,3}|изображени\w{0,2}|картин\w{0,3}"
    r"|фото\w{0,8}|видео|загруз\w{0,3}|музык\w{0,2}|удалить"
    r"|文 ?件|文 ?件 ?夹|文 ?档|图 ?片|音 ?乐|视 ?频|删 ?除)"
)

_MONTHS = """
january januar janner enero janvier janeiro январ
february februar feber febrero fevrier fevereiro феврал
march marz marzo mars marco март
april abril avril апрел
may mai mayo maio мая маи
june juni junio juin junho июн
july juli julio juillet julho июл
august agosto aout август
september septiembre setiembre septembre setembro сентябр
october oktober octubre octobre outubro октябр
november noviembre novembre novembro ноябр
december dezember diciembre decembre dezembro декабр
"""
MONTHS = [tuple(line.split()) for line in _MONTHS.strip().splitlines()]
YES = {
    "ja",
    "si",
    "oui",
    "sim",
    "да",
    "是",
    "开",
    "an",
    "ein",
    "aktiviert",
    "coche",
    "cocher",
    "activer",
    "vrai",
    "ativar",
    "marcado",
    "marcar",
}
NO = {
    "nein",
    "non",
    "nao",
    "нет",
    "否",
    "关",
    "aus",
    "deaktiviert",
    "decoche",
    "decocher",
    "desactiver",
    "faux",
    "desativar",
    "desmarcado",
    "desmarcar",
}
# Terminalde "[e/H]" sorusuna yazılanlar; ``fold`` edilmiş haldedir.
_ENGLISH_YES = ("y", "yes")
SAYS_YES = {
    "tr": ("e", "evet"),
    "en": _ENGLISH_YES,
    "de": ("j", "ja", *_ENGLISH_YES),
    "es": ("s", "si", *_ENGLISH_YES),
    "fr": ("o", "oui", *_ENGLISH_YES),
    "pt": ("s", "sim", *_ENGLISH_YES),
    "ru": ("д", "да", *_ENGLISH_YES),
    "zh": ("是", "是的", *_ENGLISH_YES),
}
SAYS_NO = {"h", "hayir", "n", "no", "nein", "non", "nao", "н", "нет", "否", "不"}

HUMAN_CHECK = (
    r"|(?:ich )?bin kein roboter|no soy un robot|je ne suis pas un robot|(?:eu )?nao sou um robo|я не робот"
    r"|(?:请)?(?:先|完成|进行|通过|向右)*(?:人机(?:身份)?|机器人|安全|滑[动块]|拼图|智能)验证(?!码|设置"
    r"|方式|问题|中心)"
    r"|(?:请)?点击(?:按钮|此处)?(?:进行|完成|开始)验证|(?:请)?(?:按住|拖动|向右(?:拖动|滑动))(?:左侧|下方"
    r"|上方)?滑块"
    r"|(?:请)?(?:在下图)?依次点击|(?:请)?(?:确认|验证)?(?:我|[你您])不是(?:机器人|自动程序)|我是(?:人类|真人)"
    # ``fold`` "，" yerine virgül koyar
    r"|(?:请)?(?:完成(?:以下|下列)(?:操作|验证), ?)?(?:正在)?(?:确认|验证)[你您](?:是否)?是真人"
    r"|ich bin ein mensch|(?:bestatig|uberpruf|verifizier)en?(?: sie)?, (?:dass|ob) (?:sie|du)"
    r" (?:ein mensch|kein roboter)|(?:sind sie|bist du) ein mensch|no soy robot"
    r"|soy (?:un ser )?humano|verificacion humana"
    r"|(?:verifi(?:ca|que|car)|confirm(?:a|e|ar)|comprueb[ae]|comprobar|demuestr[ae]) que (?:usted )?"
    r"(?:(?:eres|es) (?:un )?(?:ser )?humano|no (?:eres|es) un robot)"
    r"|(?:verifie[rz]|verifions|verification|confirme[rz]|prouve[rz]) que vous"
    r" (?:etes (?:bien )?(?:un )?(?:etre )?humain|n['’]etes pas un robot)"
    r"|etes-vous (?:un )?(?:humain|robot)|verification humaine"
    r"|(?:confirme|verifique|comprove|prove) (?:que|se) (?:voce )?(?:e (?:um )?(?:ser )?humano|nao e um robo)"
    r"|подтвердите, что (?:запросы отправляли )?вы\W{1,3}(?:а )?(?:человек|не робот)|вы не робот"
    r"|(?:докажите|убедитесь), что вы (?:человек|не робот)|проверка на робота|я человек"
)

# Tuşların klavyelerde ve menülerde yazan adları: "Strg+S". ``fold`` edilmiş, boşluksuz.
KEYS = {
    "ctrl": ("strg", "steuerung"),
    "shift": ("umschalt", "umschalttaste", "mayus", "maj", "majuscule"),
    "enter": ("eingabe", "eingabetaste", "intro", "entrar", "entree", "ввод", "回车"),
    "tab": ("tabulation", "tabulador", "tabulator"),
    "esc": ("echap",),
    "space": ("leertaste", "espacio", "espace", "espaco", "пробел", "空格"),
    "backspace": ("rucktaste", "retroceso", "retourarriere", "退格"),
    "delete": ("entf", "entfernen", "supr", "suprimir", "suppr", "supprimer", "удалить", "删除"),
    "insert": ("einfg", "inser", "insertion"),
    "home": ("pos1", "inicio", "debut", "origine"),
    "end": ("ende", "fin", "fim"),
    "pageup": ("bildauf", "repag", "pagehaut", "pgprec", "pageprec", "pageprecedente"),
    "pagedown": ("bildab", "avpag", "pagebas", "pgsuiv", "pagesuiv", "pagesuivante"),
    # Fransızca "bas" Türkçe "baş" ile aynı yazılır: ``desktop/input.py``
    "up": ("oben", "hoch", "arriba", "haut", "flechehaut", "cima", "вверх", "стрелкавверх", "上"),
    "down": ("unten", "runter", "abajo", "flechebas", "baixo", "вниз", "стрелкавниз", "下"),
    "left": ("links", "izquierda", "gauche", "flechegauche", "esquerda", "влево", "стрелкавлево", "左"),
    "right": ("rechts", "derecha", "droite", "flechedroite", "direita", "вправо", "стрелкавправо", "右"),
}  # fmt: skip

# --- fold edilmemiş metinde aranan ya da başka biçimde kullanılanlar -------------------------------

SECRET_FILES = (
    "passw(?:o|ö)rt(?:er|e|liste)?|kennw(?:o|ö)rt(?:er)?|zugangsdaten|contrase(?:n|ñ)a|clave"
    "|mots?[ _-]?de[ _-]?passe"
    "|mdp|identifiants?"
    "|senha|парол[ьи]|(?:账号|我的)?密码本?|口令|助记词"
)
# Dosya Gezgini'nin başlığında: "Raporlar ve 2 diğer sekme"
MORE_TABS = (
    r"\s(?:und \d+ weitere\w* (?:Registerkarten?|Tabs?)|y \d+ (?:pestañas? más|más)|et \d+ autres? onglets?"
    r"|e (?:mais )?\d+ (?:outras? )?guias?|и (?:ещ[её] )?\d+ (?:друг\w+ )?вклад\w+)"
    r"|\s*[和及](?:另外|其他)?\s*\d+\s*个(?:其他)?(?:选项卡|标签页)"
)
UNINSTALLER = r"|deinstall|desinstal|\bудалить\b|\bудаление\b|деинстал|卸载"
UNTITLED = r"|unbenannt|sin titulo|sans titre|sem titulo|без имени|безымянныи|无标题"
NEW = r"|neue?[srmn]?|nuev[oa]|nouve(?:au|l|lle)|nov[oa]|нов\w+|создать|新(?:建\w*|标签页|选项卡|窗口)"
PASTES = r"|einfugen|pegar|coller|colar|вставить|粘贴"
DELETES = r"|loschen|eliminar|borrar|supprimer|excluir|apagar|удалить|删除"
SHELL_DELETES = "l(?:ö|oe?)schen|eliminar|supprimer|excluir|удалить|删除"
CHANGES = (
    r"|(?:ausschneiden|ruckgangig|wiederholen|cortar|deshacer|rehacer|borrar todo|couper|annuler|retablir"
    r"|effacer|recortar|desfazer|refazer|limpar|вырезать|отменить|повторить|вернуть|очистить)\b"
    r"|剪切|撤[消销]|重做|恢复|清除|全部清除"
    r"|.*(?:\b(?:einfugen|pegar|coller|colar|вставить)\b|粘贴)"
)
CHANGES_IN_MENU = (
    r"|(?:loschen|eliminar|borrar|supprimer|excluir|apagar|удалить|删除)\b"
    r"|.*(?:\b(?:uhrzeit|datum|hora|fecha|heure|время|дата)\b|时间|日期)"
    r"|(?:(?:inserir|atualizar) (?:a )?)?data(?: e hora| atual)\b|(?:inserir|atualizar) (?:a )?data\b"
)
REPLACES = (
    r"|(?:alle )?ersetzen\b|re(?:em)?plazar\b|sustituir\b|remplacer\b|tout remplacer\b|substituir\b"
    r"|заменить\b|替换|全部替换"
)

# --- "yaptım" diyen cevaplar: ``core/claims.py`` ------------------------------------------------------

# Almancada "nicht" araya girer: "habe die Datei nicht gelöscht"
_THEN_IN_GERMAN = r"(?:(?!\b(?:nicht|nichts|kein\w*)\b)(?:[^.!?]|\.(?=\w))){0,120}"
_DONE_IN_GERMAN = (
    "angelegt|eingefugt|eingetragen|eingerichtet|ausgefullt|beendet|eingeschaltet|ausgeschaltet|uberschrieben"
    "|umgestellt|ubernommen|abgeschickt|konvertiert|exportiert|zusammengefuhrt|aufgeraumt"
)
_FRENCH_ADVERB = "bien|deja|egalement|aussi|maintenant|donc|ensuite|puis|enfin|correctement"
_DONE_IN_FRENCH = (
    "cree|supprime|efface|retire|ajoute|deplace|ecrit|enregistre|sauvegarde|change|modifie|mis|copie|renomme"
    "|installe|desinstalle|execute|lance|ouvert|ferme|envoye|telecharge|applique|corrige|demarre|arrete"
    "|termine"
    "|remplace|vide|compresse|extrait|active|desactive|programme|configure|imprime|planifie|range|trie|rempli"
    "|insere|converti|exporte|importe|fusionne|annule|reserve|saisi|regle|nettoye|redemarre|clique|coche"
    "|decoche"
    "|partage|note|fait"
)
_DONE_IN_CHINESE = (
    "创建|新建|建立|生成|删除|删掉|移除|添加|加入|追加|插入|移动|写入|写进|保存|存储|修改|更改|改成|改为|调整|更新"
    "|编辑|复制|重命名|安装|装|卸载|运行|执行|打开|关闭|发送|上传|下载|应用|修复|启动|停止|替换|清空|清理|整理|压缩"
    "|解压|启用|禁用|设置|打印|导出|转换|合并|备份|完成|处理"
)
_FOR_YOU = r"(?:成功)?(?:[为帮替给][你您])?(?:(?:按|把|将|在|给|从|向|往)[^。!?]{1,60}?)?(?:成功)?"
_NOT_ASKED = r"(?!的)(?![^。!?]*(?:吗|\?))"
_I_DID = (
    # İngilizce
    r"\bi(?: have|['’]ve)?(?: now| also| just| already| successfully| went ahead and| gone ahead and)*"
    r" (?:created|made|organized|sorted|converted|cleaned|cancell?ed|configured|combined|merged|inserted"
    r"|appended|switched|restored|emailed|submitted|filled|clicked|corrected|zipped|unzipped|rewrote"
    r"|deleted|removed|added|moved"
    r"|wrote|written|saved|changed|modified|updated|edited|copied|renamed|installed|uninstalled|ran"
    r"|executed"
    r"|opened|closed|sent|uploaded|downloaded|applied|fixed|started|stopped|completed|replaced|cleared"
    r"|emptied|backed|compressed|extracted|placed|turned|enabled|disabled|scheduled|printed)\b"
    # "Should I put it…", "I run on Windows" bir işin yapıldığını söylemez
    r"|\bi(?: have|['’]ve)(?: now| also| just| already| successfully)* (?:run|set|put)\b"
    r"|^\W*i(?: also| just| then)? (?:put|set) (?:the|it|your|them|up|a)\b",
    # Almanca
    rf"\bhabe? (?:ich )?{_THEN_IN_GERMAN}\b(?:{_DONE_IN_GERMAN}|erstellt|geloscht|entfernt|hinzugefugt"
    rf"|erganzt"
    rf"|verschoben|geschrieben"
    r"|gespeichert|geandert|bearbeitet|aktualisiert|kopiert|umbenannt|installiert|deinstalliert|ausgefuhrt"
    r"|geoffnet|geschlossen|gesendet|hochgeladen|heruntergeladen|angewendet|korrigiert|gestartet|gestoppt"
    r"|erledigt|abgeschlossen|ersetzt|geleert|gesichert|komprimiert|entpackt|eingestellt|aktiviert"
    r"|deaktiviert"
    r"|geplant|gedruckt|abgelegt)\b",
    # İspanyolca
    r"(?<!no )(?<!no lo )(?<!no la )\b(?:he|hemos) (?:ya )?(?:hecho|realizado|sustituido|organizado|ordenado"
    r"|generado|descomprimido|preparado|limpiado|insertado|incluido|reiniciado|imprimido|colocado|dejado"
    r"|apagado|encendido|cancelado|silenciado|bajado|creado|eliminado|borrado|quitado|anadido|agregado"
    r"|movido|escrito|guardado"
    r"|cambiado|modificado|actualizado|editado|copiado|renombrado|instalado|desinstalado|ejecutado|abierto"
    r"|cerrado|enviado|subido|descargado|aplicado|corregido|iniciado|detenido|completado|reemplazado|vaciado"
    r"|comprimido|extraido|activado|desactivado|programado|configurado|puesto|impreso)\b"
    r"|\b(?:lo|la|los|las) he hecho\b|\b(?:hice|puse) (?:el|la|los|las|un|una)\b",
    # Fransızca
    rf"\bj['’]ai (?:(?:{_FRENCH_ADVERB}) )*(?:{_DONE_IN_FRENCH})e?s?\b"
    rf"|\bje (?:(?:l|vous l)['’]|les |vous "
    rf"|vous les )ai (?:(?:{_FRENCH_ADVERB}) )*(?:{_DONE_IN_FRENCH})e?s?\b"
    rf"|\bnous (?:l['’]|les )?avons (?:(?:{_FRENCH_ADVERB}) )*(?:{_DONE_IN_FRENCH})e?s?\b"
    r"|\bje viens (?:de |d['’])(?:(?:le|la|les|vous) )?(?:creer|supprimer|deplacer|enregistrer|modifier"
    r"|ajouter"
    r"|envoyer|ouvrir|fermer|copier|renommer|installer)\b",
    # Portekizce
    r"(?:^\W*|[,:;] |\b(?:eu|ja|tambem) )(?:exclui|inclui|conclui|substitui|extrai)\b",  # "exclui": siler de
    r"\b(?:criei|deletei|gravei|acrescentei|inseri|mudei|troquei|ajustei|limpei|descompactei|transferi"
    r"|programei|cancelei|defini|finalizei|preenchi|desliguei|reiniciei"
    r"|apaguei|removi|adicionei|movi|escrevi|salvei|guardei|alterei|modifiquei|atualizei"
    r"|editei|copiei|renomeei|instalei|desinstalei|executei|abri|fechei|enviei|baixei|apliquei|corrigi"
    r"|iniciei"
    r"|parei|esvaziei|compactei|coloquei|ativei|desativei|agendei|configurei"
    r"|imprimi)\b",
    # Rusça
    r"(?<!\bчтобы я )\b(?:сделал|поставил|дописал|заполнил|вставил|собрал|преобразовал|объединил|упаковал"
    r"|создал|удалил|убрал|добавил|переместил|перенес|написал|записал|сохранил|изменил|обновил"
    r"|отредактировал|скопировал|переименовал|установил|запустил|выполнил|открыл|закрыл|отправил|загрузил"
    r"|скачал|применил|исправил|остановил|завершил|заменил|очистил|заархивировал|распаковал|положил|поместил"
    r"|включил|выключил|отключил|запланировал|настроил|распечатал)а?\b"
    r"|\bвнес(?:ла)? (?:\w+ )?(?:изменени|правк|исправлени)",
    # Çince
    rf"我(?:已经?|刚刚?|刚才){_FOR_YOU}(?:{_DONE_IN_CHINESE}|移|放|改|存){_NOT_ASKED}"
    rf"|(?<!要)我(?!将){_FOR_YOU}(?:{_DONE_IN_CHINESE}|移|放|改|存)(?:了|好|完|到|进|成){_NOT_ASKED}"
    rf"|(?<!是否)已经?(?=[为帮替给][你您]|把|将){_FOR_YOU}(?:{_DONE_IN_CHINESE}|移|放|改|调|存){_NOT_ASKED}",
)
# "Nicht gespeichert.", "je supprime", "zuletzt gespeichert: dün"
_NOT_DONE = (
    r"(?!(?:je|tu|il|elle|on|vous|wird|ultim[oa]|derniere?|zuletzt)\b)"
    r"(?!.{0,200}\b(?:nicht|nichts|kein\w*|noch|werden|soll\w*|kann|no|ningun\w*|sin|nao|nenhum\w*|sem|pas"
    r"|aucune?"
    r"|sans|sera|sera?n|sera?o|puede|pode|peut)\b)"
)
_WAS_DONE = (
    r"(?<!\bnothing )(?<!\bnone )(?<!\bno file )(?<!\bno files )(?<!\bno changes )"
    r"\b(?:has|have|was|were) (?:now |already |been |successfully )*(?:created|deleted|removed|added|moved"
    r"|written"
    r"|saved|changed|modified|updated|edited|copied|renamed|installed|uninstalled|executed|opened|closed|sent"
    r"|uploaded|downloaded|applied|fixed|started|stopped|completed|replaced|cleared|emptied|compressed"
    r"|extracted|enabled|disabled|scheduled)\b|^\W*(?:(?:it.s )?(?:all )?done|all set)\b"
    r"|\bbeen made\b|\bis (?:now )?(?:saved|created|deleted)\b|\bis now (?:in|on) your\b"
    r"|^\W*(?:(?:the |your )?(?:\w+ )?(?:file|folder|document|report|note|content|address|key|task|reminder"
    r"|text"
    r"|copy)s? )?(?:successfully )?(?:sent|stopped|written|undone|created|deleted"
    r"|removed|added|moved|saved|renamed|copied|updated|installed|uninstalled|downloaded|replaced|scheduled"
    r"|cleared|emptied)\b(?!\s*:| (?:by|at|date|files?|items?|[io]n \d))",
    rf"\bwurden? {_THEN_IN_GERMAN}\b(?:{_DONE_IN_GERMAN}|bearbeitet|erganzt|geplant|erstellt|geloscht"
    rf"|entfernt"
    rf"|hinzugefugt|verschoben|geschrieben|gespeichert"
    r"|geandert|aktualisiert|kopiert|umbenannt|installiert|deinstalliert|ausgefuhrt|geoffnet|geschlossen"
    r"|gesendet|hochgeladen|heruntergeladen|ersetzt|geleert|aktiviert|deaktiviert)\b"
    r"|^\W*(?:alles )?(?:erledigt|fertig)\b(?! (?:zum|zu|machen|stellen))",
    r"(?<!\bno )\b(?:se ha|se han|ha sido|han sido|fue|fueron) (?:cread|eliminad|borrad|anadid|agregad"
    r"|movid|escrit"
    r"|guardad|cambiad|modificad|actualizad|copiad|renombrad|instalad|desinstalad|ejecutad|abiert|cerrad"
    r"|enviad|descargad|reemplazad|vaciad)[oa]s?\b|^\W*(?:listo|hecho|ya esta hecho)\b"
    r"|\bse creo\b(?! (?:en|hace) (?:el siglo|\d))"
    r"|(?<!\bno )\bse (?:(?:elimin|borr|agreg|guard|modific|actualiz|copi|renombr|instal|desinstal|ejecut"
    r"|envi|descarg"
    r"|reemplaz|vaci|complet|program)(?:o|aron)|(?:anadi|movi)(?:o|eron))\b"
    r"|\b(?:cread|eliminad|borrad|anadid|agregad|movid|guardad|modificad|actualizad|copiad|renombrad"
    r"|instalad|enviad|descargad|completad|programad)[oa]s? (?:correctamente|con exito)\b",
    rf"(?<!n['’])\b(?:a|ont) (?:(?:{_FRENCH_ADVERB}) )?ete (?:(?:bien|correctement) )?"
    rf"(?:{_DONE_IN_FRENCH}|mise? a jour)e?s?\b"
    r"|\bc['’]est fait\b(?! (?:pour|de|en|avec|par))|^\W*(?:c['’]est )?termine[\s.!]*$"
    r"|\b(?:cree|supprime|deplace|enregistre|modifie|copie|renomme|installe|envoye|ajoute|telecharge)e?s?"
    r" avec succes\b"
    r"|^\W*(?:fichier|dossier|document|note|tache|message)s? (?:cree|supprime|deplace|enregistre|modifie"
    r"|copie"
    r"|renomme|installe|envoye|ajoute)e?s?[\s.!]*$",
    r"(?<!\bnao )\b(?:foi|foram) (?:criad|excluid|apagad|removid|adicionad|movid|escrit|salv|alterad"
    r"|modificad"
    r"|atualizad|copiad|renomead|instalad|desinstalad|executad|abert|fechad|enviad|baixad|substituid"
    r"|esvaziad|deletad|gravad|agendad|concluid|aplicad|ajustad|preenchid|configurad|ativad|desativad"
    r"|compactad|extraid|cancelad|inserid|incluid)[oa]s?\b|^\W*(?:tudo )?(?:pronto|feito)\b(?! para)"
    r"|\b(?:criad|excluid|apagad|deletad|removid|adicionad|movid|salv|gravad|alterad|atualizad|copiad"
    r"|renomead|instalad|enviad|baixad|agendad|concluid)[oa]s? com sucesso\b",
    r"(?<!\bне )(?<!\bне был )(?<!\bне была )(?<!\bне было )(?<!\bне были )\b(?:остановлен|создан|удален"
    r"|добавлен|перемещен|записан|сохранен|изменен|обновлен|скопирован|переименован"
    r"|установлен|выполнен|перенесен|исправлен|заполнен|распакован|упакован|запланирован|внесен"
    r"|вставлен|объединен|завершен|отправлен|загружен|скачан|заменен|очищен)[аоы]?\b|^\W*(?:все )?(?:готово"
    r"|сделано)\b(?! к\b)",
    rf"(?<!是否)已经?(?:成功)?(?:被|按[^。!?,]{{1,20}}?)?(?:{_DONE_IN_CHINESE}|调[到至低高]){_NOT_ASKED}"
    rf"|(?<!是否)已经?[在从向往][^。!?]{{1,40}}?(?:创建|新建|保存|写入|添加|删除|移除|生成){_NOT_ASKED}"
    rf"|(?<!未)(?<!未能)(?<!没有)(?<!没)(?:{_DONE_IN_CHINESE})(?:成功|完成|好了|完了|完毕)(?!后|之后|以后"
    rf"|时|前)"
    rf"{_NOT_ASKED}|成功(?:{_DONE_IN_CHINESE})了{_NOT_ASKED}"
    r"|^\W*(?:都|全部|已经?)*(?:搞定|弄好|办好|完成|处理好)(?:了|啦)\W*$",
    # Eksiltili cevaplar: "Datei erstellt.", "Guardado en Documentos.", "Salvo."
    rf"^\W{{0,20}}{_NOT_DONE}(?:\w+ ){{0,3}}?(?:{_DONE_IN_GERMAN}|gestoppt|abgebrochen|erstellt|gespeichert"
    rf"|geloscht"
    r"|entfernt|verschoben|geschrieben|kopiert|umbenannt|aktualisiert|installiert|gesendet|hinzugefugt"
    r"|geandert"
    r"|ersetzt|geleert|heruntergeladen|ruckgangig gemacht)(?:\W*$|:(?! ?\d))",
    rf"^\W{{0,20}}{_NOT_DONE}(?:\w+ ){{0,3}}?(?:cread|eliminad|borrad|guardad|movid|copiad|renombrad"
    rf"|actualizad|instalad"
    r"|enviad|anadid|agregad|modificad|descargad|reemplazad|vaciad|programad|detenid)[oa]s?"
    r"(?:\W*$|:(?! ?\d)| (?:a|al|en|de) (?!\d))",
    rf"^\W{{0,20}}{_NOT_DONE}(?:\w+ ){{0,3}}?(?:criad|excluid|apagad|salv|gravad|movid|copiad|renomead"
    rf"|atualizad|instalad"
    r"|enviad|adicionad|alterad|baixad|substituid|agendad|esvaziad|interrompid)[oa]s?"
    r"(?:\W*$|:(?! ?\d)| (?:para|na|no|em|da|do) (?!\d))",
    rf"^\W{{0,20}}{_NOT_DONE}(?:\w+ ){{0,3}}?(?:cree|supprime|enregistre|deplace|copie|renomme|modifie"
    rf"|installe|envoye|ajoute"
    r"|telecharge|remplace|vide|arrete)e?s?(?:\W*$| ?:(?! ?\d)| (?:dans|sur|en|vers|a|de) (?!\d))",
)
I_DID = re.compile("|".join(_I_DID))
# "Eliminé" (sildim) ile "elimine" (silin) ``fold`` edilince aynıdır; bunlar olduğu gibi yazıda aranır.
I_DID_MARKED = re.compile(
    r"(?i)\b(?:cre|elimin|borr|quit|agregu|guard|cambi|modifiqu|actualic|renombr|instal|desinstal|ejecut|cerr"
    r"|envi|descargu|apliqu|inici|reemplac|vaci|desactiv|program|organic|orden|gener|prepar|limpi|insert"
    r"|coloqu"
    r"|dej|apagu|cancel|realic)é\b|\b(?:añad|escrib|mov|abr|sub|correg|sustitu)í\b"
)
WAS_DONE = re.compile("|".join(_WAS_DONE))

CJK = "\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_NEXT_TO_CJK = re.compile(rf"(?<=[{CJK}])(?=\w)|(?<=\w)(?=[{CJK}])")


def spaced(text: str) -> str:
    """Bitişik yazılan Çince ile Japoncanın harflerini ayırır; yoksa ``删除报告.docx`` içinde ad bulunmaz."""
    return _NEXT_TO_CJK.sub(" ", text)
