# Telegram Places Marketplace

Open-source прототип маркетплейса мест в Telegram: авторы и гиды продают
карточки красивых мест, пейзажей и заброшек. Превью (фото/видео, район,
описание) бесплатно, точные координаты открываются за Telegram Stars.

Каждый может поднять свой маркетплейс: один бот, админ-панель, а пользователи
могут создавать персональные боты через Telegram Managed Bots.

> Статус: рабочий прототип. Каталог, оплата Stars, заказы с автоотменой,
> отзывы, промокоды, баланс автора и админка реализованы. Выплаты авторам,
> запуск дочерних ботов и шифрование их токенов — следующие шаги (см.
> «Ограничения» и «Безопасность»).

## Позиционирование: конструктор Telegram-магазинов

Стратегия — сначала зайти в нишу, где **каждый может быстро сделать свой
Telegram-магазин**, а маркетплейс мест — первый шаблон и витрина.

Чем это отличается от обычных конструкторов ботов и магазинов:

- **Создание бота в один тап через Managed Bots.** Пользователь не идёт в
  BotFather, не копирует токен и ничего не вставляет: нажимает «Персональный
  бот», подтверждает создание в Telegram — магазин готов.
- **Магазин целиком внутри Telegram:** каталог, оплата Stars, отзывы и
  уведомления без сайта, эквайринга и отдельных аккаунтов.
- **Витрина/маркетплейс как источник трафика.** Главный маркетплейс собирает
  покупателей и авторов; персональный магазин получает не только свой бот, но
  и поток с общей витрины. Обычный конструктор трафик не даёт.
- **Open-source и self-host:** код открыт (MIT), запускается на своём
  ноутбуке/сервере одной командой, данные — в своей SQLite.

Архитектура multi-tenant с самого начала: **магазин (shop)** — отдельная
сущность с владельцем, персональным managed bot и **шаблоном**. Первый шаблон
— «места/координаты» (`places`); товары и разделы принадлежат магазину,
главный маркетплейс — тоже магазин, только общий. Позже добавляются другие
шаблоны цифровых товаров (гайды/файлы, платный доступ и т.д.) без переделки
ядра: реестр шаблонов — `app/templates.py`.

### Экономика персонального бота (честно)

Stars от продаж в персональном боте падают на баланс **этого бота**, а вывести
их может только его владелец. Поэтому комиссия платформы с персональных
магазинов **не удерживается автоматически** — технически её не из чего
удержать. Монетизация персональных магазинов — подписка, премиум-функции
(аналитика, продвижение в витрине, свои разделы) и реклама. Комиссия с
продаж работает на **главном маркетплейсе**, где Stars проходят через баланс
главного бота и делятся внутренним учётом между авторами и площадкой.

## Возможности

- Главное меню: Украина первой, затем популярные Telegram-страны; История,
  Пополнение, Вывод, Скидки, Персональный бот, Активировать промо, Купоны,
  История балансов, Отзывы, Правила, Связаться с нами, блок рекламы и ссылка
  на канал.
- Поток покупки: страна → город (Днепр, Запорожье, Киев, Львов, Одесса,
  Харьков и др.) → тема/подтема (пейзаж, речка, заброшка…) → карточка с
  районом, фото, описанием и ценой → «Купить» → счёт Stars (XTR).
- **Резервация:** нажатие «Купить» создаёт pending order на 30 минут
  (`RESERVATION_TTL_MINUTES`). Напоминания перед отменой нет: если оплата не
  поступила, заказ автоматически отменяется, скидка/купон и удержание даты
  освобождаются, а покупатель получает сообщение об отмене с кнопками
  «Вернуться к карточке» / «Купить снова». Сам счёт Stars может остаться
  видимым в чате, но бот отклонит оплату по истёкшему заказу на этапе
  `pre_checkout_query`.
- После оплаты: координаты и детали, просьба отметить планируемую дату визита
  (разброс ±3 дня; мягкое предупреждение, если на эти даты место уже заказано
  кем-то ещё), просьба не мусорить и беречь место, оценка и отзыв.
- Отзывы внутри Telegram: по месту, по автору, общий список.
- Промокоды/купоны на скидку, активация промо, скидка видна в карточке.
- Баланс автора за вычетом комиссии, история балансов/продаж, заявка на вывод.
- Добавление места автором пошаговым диалогом + модерация в админке.
- Команды `/terms` и `/paysupport`.
- Минимальные цены по странам (цена для покупателя): Украина/Россия 500 ⭐,
  Испания 500 ⭐, Словакия 750 ⭐, Австрия 1000 ⭐. Проверка минимума — при
  создании объявления автором и в админке. Минимумы меняются в админке.
- Комиссия площадки — **15%** с продажи на главном маркетплейсе (автор
  получает 85%; настраивается в .env/админке). В персональных ботах комиссия
  не удерживается: Stars там падают владельцу бота.
- Оплата цифровых карточек — только Telegram Stars (правила Telegram).
  Оплата картой/криптой за цифровые товары не добавляется: за это бот могут
  заблокировать. `app/payments.py` — только выключенный интерфейс провайдеров
  на будущее для физических товаров/реальных услуг.

## Админ-панель и мастер настройки

Локальный веб-интерфейс (пароль из `ADMIN_PASSWORD`, логин `admin`):

- **Мастер первой настройки** (`/settings`): название маркетплейса,
  картинка/логотип, приветствие, канал, канал-витрина, группа-журнал,
  контакты, реклама, комиссия, TTL резервации. Настройка — на администраторе:
  покупатель в боте сразу переходит к выбору страны и покупке.
- CRUD стран, городов, тем и подтем, объявлений, промокодов.
- Модерация объявлений (одобрить/отклонить/скрыть), публикация одобренной
  карточки в канал-витрину одной кнопкой.
- Просмотр продаж, заказов/резерваций, заявок на вывод, отзывов,
  персональных ботов.
- Экспорт базы в JSON и импорт обратно.

Админка по умолчанию слушает `127.0.0.1`. Не публикуйте её в интернет без
reverse proxy с TLS и сильного пароля.

## Персональные боты (Managed Bots)

Кнопка «Персональный бот» даёт ссылку вида
`https://t.me/newbot/{manager_username}/{suggested_username}?name={name}`.
Username должен заканчиваться на `bot`. Telegram создаёт дочернего бота,
присылает менеджеру update `managed_bot`, бот запрашивает токен через
`getManagedBotToken`, создаёт магазин владельца и **сразу запускает
дочернего бота как живой магазин** (отдельный polling-поток в том же
процессе; при перезапуске все зарегистрированные персональные магазины
поднимаются автоматически, падение одного не роняет главный бот).
Каталог дочернего бота изолирован по `shop_id`: покупатель видит только
места этого магазина, заказы и счета Stars идут через токен этого бота,
комиссия платформы внутри персонального бота не удерживается (Stars падают
владельцу бота). Главный маркетплейс остаётся общей витриной всех магазинов.
Premium для создания не обязателен, но лимиты на количество ботов
у Premium выше — проверяйте актуальные условия Telegram перед запуском.

Для работы нужно включить **Bot Management Mode** у главного бота в BotFather
и задать `TOKEN_ENCRYPTION_KEY` в `.env` (см. «Безопасность»): без ключа
токен дочернего бота не сохраняется и магазин не запускается.

## Где хранятся данные: сервер, Telegram-группа, Notion не нужен

Практичная схема, которая реализована здесь:

- **Ядро — SQLite на вашем сервере или отдельном ноутбуке.** Бот работает
  через long polling, публичный IP и домен не нужны: ноутбук сам ходит в
  Telegram API. Координаты, заказы, балансы и отзывы лежат в одном файле
  `marketplace.db`.
- **Telegram как медиа-хранилище:** фото-превью, присланные автору боту,
  хранятся в Telegram, в базе — только `file_id`. Файлы не занимают диск
  ноутбука и мгновенно отправляются покупателям.
- **Приватная Telegram-группа-журнал (опционально):** добавьте бота в
  закрытую группу и укажите `TELEGRAM_LOG_CHAT_ID` (или ID в настройках
  админки) — туда падают логи продаж и новых мест на модерации, а файл
  экспорта базы можно периодически скидывать туда документом как бэкап.
- **Не храните основную базу в группе:** сообщения нельзя нормально
  запрашивать и обновлять, а координаты, балансы и заказы в открытом виде в
  чате — риск утечки и хаоса. Группа — журнал и бэкап, не база данных.
- Notion для этого не нужен вообще.

Экспорт/импорт и бэкап:

```bash
python3 -m app.main export backup.json     # JSON-экспорт всей базы
python3 -m app.main import backup.json     # импорт (заменяет все данные)
python3 -m app.main backup-db copy.db      # копия файла SQLite
```

То же самое доступно в админке: «Настройки» → «Резервная копия».

## Универсальный мастер первой настройки: «Кто вы?»

Бот безумно универсальный: при первом запуске в терминале (или командой
`python3 -m app.main setup`) мастер задаёт короткие вопросы по одному,
с прогрессом «Шаг X из 5», кнопками назад/пропустить:

1. **Кто вы?** 📍 Места/гид · 🍽 Ресторан/кафе · 🏨 Отель/апартаменты ·
   🧹 Клининг · 🛍 Магазин товаров · 🎓 Курсы/цифровые продукты ·
   💇 Услуги (салон/мастер) · 🚕 Транспорт/экскурсии · ✍️ Другое.
2. Страны и порядок в главном меню.
3. Валюта/оплата (подставляется из шаблона).
4. Название и логотип.
5. Подтверждение с предупреждением.

Под каждый тип — готовый шаблон (`app/templates.py`): категории, поля
карточки, тип оплаты, тексты меню и seed-примеры (попадают на модерацию
в админку). Ресторан: меню, доставка/самовывоз; отель: номера и даты;
клининг: услуги, адрес и время; курсы и места — цифровое, только Stars;
физическое/услуги — крипта/карта через провайдеров.

После утверждения шаблона лишнее **скрывается feature flags**
(`feature_<раздел>` в настройках), код из репозитория не удаляется.
Мастер предупреждает: «Остальные разделы будут скрыты. Чтобы вернуть,
включите их в настройках босса (админка → Настройки → Шаблон и разделы)
или переустановите бота». Там же шаблон можно сменить, а любой раздел —
включить обратно тумблером.

## Мастер первой настройки: физические товары или цифровые?

Тип оплаты следует из шаблона выше; старый вопрос мастера «Вы продаёте
физические товары или реальные услуги?» по-прежнему принимается как
ответ на первый шаг для совместимости:

- **Нет** (цифровые товары): оплата только **Telegram Stars**, крипта и
  карта принудительно выключены. По правилам Telegram цифровые товары
  внутри бота нельзя продавать за другую валюту/крипту — бот могут
  заблокировать.
- **Да**: для объявлений с типом «физический товар» или «реальная услуга»
  можно подключить **Bitcoin/крипту через CryptoBot Crypto Pay**
  (BTC, USDT, TON). Токен получают в @CryptoBot → Crypto Pay → Create App
  и прописывают в `.env` как `CRYPTO_PAY_TOKEN` (не в чат, не в git).
  Счета создаются автоматически, статус проверяется кнопкой «Я оплатил»
  (polling getInvoices) или вебхуком `POST /webhooks/cryptobot`
  (подпись HMAC проверяется). **Цифровые карточки мест при этом всё
  равно оплачиваются только Stars** — тип товара определяет платёжный
  метод, смешанный каталог не позволяет оплатить цифровое криптой.
  Интеграция Crypto Pay реализована по документации и пока не проверена
  вживую без токена владельца.

Выбор сохраняется в настройках и меняется позже в админке → Настройки →
«Тип товаров и оплата» (с предупреждением).

## Акции, скидки и рефералка

Раздел бота «🎁 Акции» показывает только активные акции; истёкшие
исчезают сами, история и все начисления видны в админке → «Акции и
скидки», там же тумблеры, проценты/суммы и даты начала/авто-завершения
(пустая дата окончания — вручную). Даты — Europe/Kyiv.

- Скидка на покупки: до 1 января −90%, до 1 февраля −50%; в карточке
  старая цена зачёркнута, бейдж «−90% до 1 января». Порядок: сначала
  акция, затем промокод, минимум 1 ⭐. По умолчанию скидку финансирует
  **платформа** (автор получает 85% полной цены, разница — отдельный
  расход площадки в учёте); в админке можно переключить на автора.
- Присоединившимся до 1 января: +10% на баланс на 1 января 00:00 (Киев),
  один раз, снапшот восстанавливается из ledger.
- Бонусы к доходу автора: 1 янв +50%, 2 +40%, 3 +30%, 4 +20%, 5 +10%,
  6 +5%, 7 +1% — только на реальный доход от оплаченных покупок.
- «Приведи друга»: ссылка `t.me/<бот>?start=ref_<код>`. 5 000 ⭐ — после
  первой **оплаченной** покупки друга (не за регистрацию, защита от
  фейков), плюс возврат 100% комиссии площадки с покупок друга до
  1 января и 50% до 1 февраля; кап на пользователя и ручная проверка
  подозрительных начислений в админке. Бонусы выводятся по обычным
  правилам (акция: минимум вывода 100 ⭐ до 1 марта).

## Запуск

Требуется только Python 3.10+; зависимостей нет (стандартная библиотека:
raw Bot API long polling + `sqlite3` + `http.server`). Поэтому проект легко
запускается где угодно и выкладывается на GitHub без `pip install`.

```bash
git clone <ваш-форк>
cd telegram-places-marketplace
cp .env.example .env        # BOT_TOKEN, ADMIN_PASSWORD, TOKEN_ENCRYPTION_KEY
python3 -m app.main seed    # создать базу и seed-каталог (TEST-карточки)
python3 -m app.main both    # бот + админка
# или по отдельности:
python3 -m app.main bot
python3 -m app.main admin
```

Админка: http://127.0.0.1:8765 (логин `admin`, пароль из `.env`).
Сначала пройдите мастер настройки в `/settings`.

### Создание бота в BotFather

1. Напишите @BotFather → `/newbot`, задайте имя и username (заканчивается на
   `bot`), скопируйте токен в `.env` как `BOT_TOKEN`.
2. Для персональных ботов включите у этого бота **Bot Management Mode**
   (настройки бота в BotFather).
3. Сгенерируйте `TOKEN_ENCRYPTION_KEY` для `.env` (команда — в `.env.example`
   и разделе «Безопасность»); без него персональные магазины не запустятся.
4. `MANAGER_BOT_USERNAME` можно не заполнять — возьмётся из `getMe`.
5. По желанию: `/setcommands` — `start`, `terms`, `paysupport`, `add`.
6. По желанию: `OWNER_TELEGRAM_ID` (ваш Telegram user id) — при первом
   `/start` владельца бот создаст фирменный стикерпак Places Market
   (18 ярких стикеров, включая нейтральные иконки стран 🌻🏔️🏰🌲☀️🌾🌙🌍
   вместо флагов; если доступен ffmpeg — анимированные video-стикеры
   WebM, иначе статичные PNG; Pillow/ffmpeg нужны только для генерации,
   ядро бота остаётся на стандартной библиотеке). До создания пака бот
   использует эмодзи-интерфейс без стикеров. Custom emoji в кнопках
   требуют Telegram Premium владельца пака и не выдумываются: без
   Premium используются обычные эмодзи и стикеры. Отдельно от
   стикерпака создаётся пак кастомных эмодзи-реакций (16 символов без
   текста, 100x100, `app/emoji_reactions.py`), а бот ставит реакции
   на ключевые события: покупка 🎉, отзыв ❤️, новое место 📍
   (без пака — обычные эмодзи).

Альтернатива `BOT_TOKEN` в Muse: токен хранится в защищённом хранилище
коннектора, а в `.env` ставится `TELEGRAM_CONNECTOR=custom.telegram-bot`
(токена в файлах нет; запросы несут короткоживущий surrogate).

### Отдельный ноутбук / Chromebook

- Подойдёт любой ноутбук, который не выключается: бот — лёгкий процесс,
  long polling не требует публичного IP, проброса портов и домена.
- Chromebook: включите Linux (Настройки → Дополнительно → Разработчикам →
  Среда разработки Linux), внутри Linux-контейнера поставьте Python 3 и
  запустите проект как выше. Админка будет доступна в браузере ChromeOS по
  `http://127.0.0.1:8765`. Не давайте Chromebook засыпать при закрытой крышке,
  иначе бот встанет.
- Автозапуск на Linux (systemd user service):

```ini
# ~/.config/systemd/user/places-marketplace.service
[Unit]
Description=Telegram Places Marketplace
After=network-online.target

[Service]
WorkingDirectory=%h/telegram-places-marketplace
ExecStart=/usr/bin/python3 -m app.main both
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now places-marketplace
loginctl enable-linger $USER   # чтобы сервис жил без входа в систему
```

На обычном ноутбуке без systemd подойдёт простой вариант: `nohup python3 -m
app.main both > bot.log 2>&1 &` и автозапуск через планировщик вашей ОС.

## Конфигурация (.env)

См. `.env.example`. Главное: `BOT_TOKEN`, `ADMIN_PASSWORD`,
`COMMISSION_FIXED_STARS`, `COMMISSION_PERCENT`, `MIN_WITHDRAWAL_STARS`,
`RESERVATION_TTL_MINUTES`, `TELEGRAM_LOG_CHAT_ID`, `SHOWCASE_CHANNEL_ID`,
`CHANNEL_URL`, `SUPPORT_CONTACT`, `ADS_CONTACT`, `DB_PATH`.

Настройки из мастера в админке (название, логотип, приветствие, канал,
реклама, комиссия, TTL) имеют приоритет над `.env`.

## Архитектура

```
app/
  config.py       # env-конфигурация
  logic.py        # чистая логика: комиссия, минимумы, промо, даты ±3, дерево тем, ссылки managed bots
  db.py           # SQLite: каталог, заказы, покупки, ledger, отзывы, настройки
  seed.py         # страны/города/темы и TEST-карточки
  templates.py    # реестр шаблонов магазинов (первый — places)
  telegram_api.py # минимальный клиент Bot API на urllib
  bot.py          # бот: меню, каталог, оплата Stars, sweep просроченных заказов
  admin.py        # админ-панель на http.server
  backup.py       # JSON экспорт/импорт, бэкап SQLite
  main.py         # CLI: seed | bot | admin | both | export | import | backup-db
tests/            # unittest: логика, БД, истечение резервации, экспорт/импорт
```

## Ограничения Stars и выплат (честно)

- Цифровые товары внутри Telegram оплачиваются только Stars (валюта `XTR`).
- Stars от продаж падают на баланс владельца бота. Автоматически разделить их
  между авторами внутри Telegram нельзя, поэтому бот ведёт внутренний баланс
  каждого автора, а реальная выплата делается владельцем **вне Telegram**
  после заявки на вывод и проверки. Это прямо написано в `/terms`.
- Вывод Stars владельцем — через Fragment в TON, с холдом и минимумом по
  правилам Telegram; проверяйте актуальные условия перед запуском.
- Возвраты: бот может вернуть Stars покупателю (`refundStarPayment`) —
  в прототипе возврат делается вручную через поддержку `/paysupport`,
  автоматическая отмена начисления автору — следующий шаг.

## Безопасность

- Никогда не коммитьте `.env` и реальные токены; `.gitignore` это закрывает,
  но проверяйте перед пушем на GitHub.
- Токены дочерних (managed) ботов хранятся в SQLite **зашифрованными**
  (аутентифицированное шифрование на HMAC-SHA256, `app/crypto.py`), ключ —
  `TOKEN_ENCRYPTION_KEY` в `.env`, вне базы:
  `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`.
  Без ключа токен не сохраняется вообще; токены открытым текстом из раннего
  прототипа при старте с ключом автоматически перешифровываются. Токены не
  показываются в админке и не попадают в JSON-экспорт. Потеря ключа =
  персональные боты не запустятся (владельцам придётся пересоздать ботов),
  поэтому храните ключ как пароль и не коммитьте `.env`.
- Админка: сильный `ADMIN_PASSWORD`, по умолчанию только localhost.
- Координаты и балансы не публикуются в группу-журнал и канал-витрину: в лог
  идут только название места и сумма продажи, в витрину — превью без координат.
- Авторы должны продавать только места с честным легальным доступом; продажа
  инструкций по незаконному проникновению запрещена правилами площадки.

## Тесты

```bash
python3 -m unittest discover -s tests -v
```

Покрыты: комиссия, минимальные цены по странам, промокоды, предупреждение о
датах ±3 дня, дерево категорий, ссылки managed bots, начисление автору без
двойного кредита, вывод с холдом, **истечение резервации через 30 минут с
освобождением купона**, настройки и экспорт/импорт, **шифрование токенов
дочерних ботов (round-trip, подмена, неверный ключ, отсутствие токена в
экспорте), изоляция каталога персонального магазина и миграция legacy-токенов**
(34 теста, включая эмодзи-интерфейс и коннекторный режим).

## Что пока заглушка / следующий шаг

- Персональные боты запускаются как отдельные магазины в том же процессе;
  при большом числе магазинов polling-потоки стоит вынести в отдельные
  процессы/воркеры. Живой тест на настоящем Telegram ещё не проведён.
- Выплата авторам — ручная вне Telegram, автоматики нет.
- Возврат Stars и отмена начисления автору — вручную через поддержку.
- Видео-превью: фото по `file_id` поддержано, видео — аналогично, но диалог
  добавления пока принимает фото/URL.
- Mini App-витрина с сеткой и фильтрами может быть добавлена поверх той же
  базы и логики.

## Лицензия

MIT — см. `LICENSE`. Форкайте, запускайте свой маркетплейс мест.

---

## English summary

Open-source prototype of a Telegram marketplace for places: authors sell place
cards (landscapes, viewpoints, abandoned places), previews are free, exact
coordinates unlock for Telegram Stars. Pure Python 3 standard library (raw Bot
API long polling + SQLite + `http.server` admin panel), no dependencies.

Features: country → city → topic/subtopic catalog (Ukraine first), Stars
invoices (XTR), 30-minute unpaid reservation auto-cancel with a Telegram
message to the buyer (no advance reminder; expired invoices are rejected at
`pre_checkout_query`), visit-date ±3-day crowd warning, in-Telegram reviews,
promo codes/coupons, author balance with 15% platform commission (
10–15% recommended), withdrawal requests, add-listing dialog with moderation,
`/terms` and `/paysupport`, personal bots via Telegram Managed Bots
(`t.me/newbot/...` links, `managed_bot` update, `getManagedBotToken`, child-bot
registry, live child-shop bots with shop-isolated catalogs and encrypted
child tokens), admin setup wizard (name, logo, greeting, channel, ads, commission,
reservation TTL), optional private Telegram log group and showcase channel,
JSON export/import and SQLite backup.

Data lives in SQLite on your server/laptop (long polling, no public IP
needed); Telegram stores media via `file_id` and can host the admin log group
and backup files, but is not the database. Author payouts happen outside
Telegram (Stars cannot be split between authors automatically); child-bot
tokens are encrypted at rest with TOKEN_ENCRYPTION_KEY and never exported.

Run: `cp .env.example .env`, set `BOT_TOKEN`/`ADMIN_PASSWORD`/
`TOKEN_ENCRYPTION_KEY`, then
`python3 -m app.main both`. Tests: `python3 -m unittest discover -s tests -v`.
MIT licensed.

## Product types, moderation, socials, affiliate

- Sellers pick a product type when adding a listing: **digital**
  (coordinates/guide — Telegram Stars only), **physical good**, or **real
  service**. Physical goods and services are published **only after
  moderation**, because a payment-rules violation can get the bot blocked
  and hurts the marketplace's reputation; sellers are told the check may
  take time.
- Moderators can move a listing to another type/category, reject or block a
  listing or a seller with a reason; the seller is notified in the bot.
- Optional **expedited moderation** (default 100 ⭐, price in boss settings):
  paid by a normal Stars invoice (idempotent), moves the listing to the top
  of the moderation queue flagged "🚨 Оплачена ускоренная модерация" and
  sends an emergency notification to `OWNER_TELEGRAM_ID`. Payment does not
  guarantee approval.
- Author/shop and platform socials — Instagram, TikTok, YouTube, Telegram
  channel, website — are empty by default, validated, and shown as buttons
  only when filled. The profile shows the user's own referral link with its
  owner, a share button and referral statistics; the admin lists referrals
  with link owner, who invited whom, and awards.
- **Telegram Stars Affiliate Program**: the bot has a section explaining how
  users join (Settings → My Stars) and how the owner enables it (bot/mini
  app profile → Affiliate Program). There is no Bot API method to create a
  program, so enabling is manual by the owner; commission/duration are boss
  settings defaulting to 0/off because they can later only be increased.

## Nearby, free, escrow, secret delivery

- **📍 Near me**: the user shares a location (`request_location`), radius
  1/5/25/100 km, listings sorted by haversine distance. Exact coordinates
  of paid places are never shown — only approximate distance and district.
  The search location is not persisted. Pickup locations are fuzzed to
  ~1 km; users are warned not to share their home address.
- **🎁 Free / sell nearby**: free listings (price 0, "Забрать" connects via
  the bot without personal contacts, seller marks "забрано") and nearby
  goods with a pickup location auto-filled from a shared location.
- **🔒 Escrow**: buyer pays Stars to the bot, the amount is held in the
  internal ledger (Stars physically sit on the bot balance — the hold is
  marketplace accounting, stated honestly in the UI). Seller marks
  delivered → buyer confirms → release after a configurable delay
  (default 24 h, 0 = immediately) or auto-release if the buyer stays
  silent (default 72 h). 15% commission on release. Disputes freeze the
  deal; the admin refunds (Telegram `refundStarPayment` first, ledger
  compensation as fallback), pays the seller, or splits.
- **🔐 Secret delivery**: seller attaches a hidden photo + text (address,
  lock code, instructions). Preview never shows it; it is sent after
  payment, or for escrow either right after payment-to-hold or after
  buyer confirmation (seller's choice). Secrets are redacted from
  reviews, the showcase channel and logs.
- **Fast seller path**: "🛍 Я продаю физические товары" / author quick
  path — title → photo → where → price → delivery (pay for secret text /
  secret picture / pickup / escrow) → preview → moderation, in a few taps.
- Contact with authors is **only through the bot** (relay dialogs, no
  username disclosure, anti-spam, blocking). Reports (fraud = critical)
  are prioritised in the admin panel. **🔥 Top** ranks by sales/rating/
  views with paid promotion (price in boss settings); Telegram does not
  allow coloured buttons, so badges are emoji (🔥💎⭐).
- **✅ Seller verification**: badge in profile/cards; 50,000 ⭐, free
  until 2027-01-01, −70% until 2027-02-01, −10% until 2027-03-01
  (Europe/Kyiv, prices/dates in boss settings, campaign in the promo
  engine with auto-hide and history). Application = who you are, socials,
  document links/description — no passport uploads. Payment does not
  guarantee approval.
- Favorites with price-drop alerts, saved search, author subscriptions,
  make-an-offer bargaining (accepted price = personal 48 h invoice),
  48 h holds, similar listings, trust badges. Notifications are capped
  per user and can be switched off in the profile.
- Languages: main screens RU/EN/UK/SK; long add-listing dialogs are
  still Russian (stated honestly in the profile).

## Plugins and moderation extension point

Owner-installed plugins live in `plugins/` (see `plugins/README.md` and
`plugins/example_badge.py`): manifest + menu/card/payment/callback/text/
sweep hooks, enabled by name in boss settings (`plugins_enabled`).
Nothing is downloaded or executed automatically — only code the owner
installs.

Bundled plugin `vienna_transport` («🚇 Вена: транспорт») is **on by
default** for the places template with Austria in the main menu
countries (saving `plugins_enabled` in the admin panel overrides the
default; empty = off). It is a legal-ticket helper only: a calculator
for the cheapest legitimate Wiener Linien option (2026 digital fares:
single €3.00, 24 h €9.70, 7 days €25.20, 31 days €65.20, Jahreskarte
€461 digital/€467 card, Jugend/Senior €294/€300, KlimaTicket Ö
€1400/€1050 — always re-check current prices), renewal reminders
30/7/1 days before a Jahreskarte/KlimaTicket expires (with the
monthly-debit auto-renewal / cancel-one-month-before warning), a
general «keep your ticket handy» trip reminder (line + exit station),
passenger reports about delays (top priority), closed stations,
repairs and crowding (2 h TTL), saved frequent routes with delay
notifications (route input by text, line+stations, or geolocation
nearest-station),
and links to the official WienMobil ticket shop and klimaticket.at.
No tickets are sold inside the bot, and inspector locations or
warnings about specific checks are not collected or shown.

Illegal goods are currently caught by **manual moderation** (all
physical/service listings are moderated; reports are prioritised). The
owner's future AI moderation plugs into `moderation_ai_hook`
(`app/moderation.py`, default OFF, interface: check listing →
`ok`/`flag`/`block` with a reason, via a plugin `moderation` hook and
the `moderation_ai_enabled` setting). No AI is connected by default.

## Backups and moving to a new bot

- Automatic daily JSON backup into `backups/` with rotation (14 files),
  plus manual export/import in the admin panel. The export covers users,
  listings, orders, balances (ledger), reviews, campaigns and settings.
  Child-bot tokens never travel in backups.
- Honest limit: listing photos are Telegram `file_id` values and may not
  survive a bot change. The admin panel can optionally download the
  actual photo files into `backups/photos` (needs a direct `BOT_TOKEN`;
  in connector mode the token never reaches this process).
- **Migration plan** (bot blocked / fresh start): create a new bot in
  @BotFather → put the new token into `.env` as `BOT_TOKEN` (keep
  `TOKEN_ENCRYPTION_KEY`/`ADMIN_PASSWORD`) → import the backup
  (`python3 -m app.migrate backup.json marketplace.db` or the admin
  form) → `python3 -m app.main both` → announce the new bot with the
  admin broadcast (through the old bot while it works) or a channel post.
