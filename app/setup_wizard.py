"""Universal first-run setup wizard (also: python3 -m app.main setup).

Short questions, one at a time, with progress «Шаг X из 5», back/skip:
  1. Кто вы? (business template buttons, numbered in the console)
  2. Страны и порядок в главном меню
  3. Валюта/оплата (derived from the template; owner can adjust)
  4. Название и логотип
  5. Подтверждение с предупреждением: other sections get hidden via
     feature flags (code stays in the repo; re-enable in admin settings
     or reinstall the bot).

Payment rails: digital goods inside Telegram are Telegram Stars only
(Telegram rules); physical goods / real services may use CryptoBot
Crypto Pay / card providers. Legacy «да/нет» answer to the first
question still works (physical yes/no) for old installs/scripts.
"""
from __future__ import annotations

from .db import Database
from .templates import ALL_FEATURES, BUSINESS_TEMPLATES

QUESTION = ("Вы продаёте физические товары или реальные услуги? "
            "(например: печатные гайды, экскурсии, фотосессии) [да/нет]: ")

HIDE_WARNING = ("⚠️ Остальные разделы будут скрыты. Чтобы вернуть, включите "
                "их в настройках босса (админка → Настройки → Шаблон и "
                "разделы) или переустановите бота. Код из проекта не "
                "удаляется.")

TOTAL_STEPS = 5


def sells_physical(db: Database) -> bool:
    return db.get_setting("sells_physical_goods", "no") == "yes"


def save_choice(db: Database, physical: bool) -> None:
    db.set_setting("sells_physical_goods", "yes" if physical else "no")
    db.set_setting("setup_goods_done", "1")


def feature_enabled(db: Database, feature: str) -> bool:
    """Feature flag; unset = enabled (existing Places installs unchanged)."""
    return db.get_setting(f"feature_{feature}", "1") != "0"


def set_feature(db: Database, feature: str, enabled: bool) -> None:
    if feature not in ALL_FEATURES:
        raise ValueError(f"unknown feature: {feature}")
    db.set_setting(f"feature_{feature}", "1" if enabled else "0")


def current_template(db: Database) -> str:
    slug = db.get_setting("business_template", "places")
    return slug if slug in BUSINESS_TEMPLATES else "places"


def apply_template(db: Database, slug: str, *, seed_examples: bool = True) -> dict:
    """Apply a business template: categories, payment type, menu texts,
    feature flags (the rest hidden), seed examples. Returns summary."""
    if slug not in BUSINESS_TEMPLATES:
        raise ValueError(f"unknown template: {slug}")
    tpl = BUSINESS_TEMPLATES[slug]
    db.set_setting("business_template", slug)
    save_choice(db, tpl["product_type"] != "digital")
    db.set_setting("shop_currency", tpl["default_currency"])
    db.set_setting("greeting", tpl["greeting"])
    for feature in ALL_FEATURES:
        set_feature(db, feature, feature in tpl["features"])
    # Categories: chosen template active, other templates' hidden.
    chosen = {s for s, _n in tpl["categories"]}
    all_template_slugs = {s for t in BUSINESS_TEMPLATES.values()
                          for s, _n in t["categories"]}
    for index, (cat_slug, name) in enumerate(tpl["categories"], start=1):
        row = db.one("SELECT id FROM categories WHERE slug = ?", (cat_slug,))
        if row:
            db.execute("UPDATE categories SET is_active = 1, name = ?, "
                       "sort_order = ? WHERE id = ?",
                       (name, index, row["id"]))
        else:
            db.execute("INSERT INTO categories (parent_id, name, slug, "
                       "sort_order, is_active) VALUES (NULL,?,?,?,1)",
                       (name, cat_slug, index))
    for other in all_template_slugs - chosen:
        db.execute("UPDATE categories SET is_active = 0 WHERE slug = ?",
                   (other,))
    created = 0
    if seed_examples:
        created = _seed_examples(db, slug, tpl)
    return {"template": slug, "categories": len(chosen),
            "features_on": list(tpl["features"]),
            "features_off": [f for f in ALL_FEATURES
                             if f not in tpl["features"]],
            "examples_created": created,
            "product_type": tpl["product_type"],
            "payment": tpl["payment"]}


def _seed_examples(db: Database, slug: str, tpl: dict) -> int:
    country = db.one("SELECT id FROM countries ORDER BY sort_order LIMIT 1")
    if not country:
        return 0
    city = db.one("SELECT id FROM cities WHERE country_id = ? "
                  "ORDER BY sort_order LIMIT 1", (country["id"],))
    author = db.upsert_user(-1001, "test_author", "Тестовый автор")
    shop = db.main_shop()
    created = 0
    for title, cat_slug, price in tpl["seed_examples"]:
        if db.one("SELECT id FROM listings WHERE title = ?", (title,)):
            continue
        cat = db.one("SELECT id FROM categories WHERE slug = ?", (cat_slug,))
        if not cat:
            continue
        digital = tpl["product_type"] == "digital"
        db.create_listing(
            author_id=author["id"],
            shop_id=shop["id"] if shop else None,
            country_id=country["id"],
            city_id=city["id"] if city else None,
            category_id=cat["id"], title=title,
            description=f"Пример карточки шаблона «{tpl['name']}». "
                        f"Поля: {', '.join(tpl['card_fields'])}. "
                        "Отредактируйте или удалите в админке.",
            price_stars=price if digital else 500,
            price_amount="" if digital else str(price),
            price_currency="" if digital else tpl["default_currency"],
            product_type=tpl["product_type"], status="pending")
        created += 1
    return created


def ask_countries(db: Database, input_fn=input, print_fn=print) -> None:
    """Which countries, in which order, in the main menu (GitHub version:
    nothing preset — the owner chooses; empty = show all)."""
    countries = db.countries(active_only=False)
    if countries:
        print_fn("🌍 Страны в каталоге: " + ", ".join(
            f"{c['code']} ({c['name']})" for c in countries))
    answer = str(input_fn(
        "Какие страны показывать в главном меню и в каком порядке? "
        "Коды через запятую, например UA,AT,SK,DE. Остальные уйдут в "
        "«🌍 Другие страны». Пусто = все страны в главном меню: ")).strip()
    codes = [c.strip().upper() for c in answer.split(",") if c.strip()]
    known = {c["code"] for c in countries}
    codes = [c for c in codes if c in known]
    if codes:
        db.set_setting("main_country_codes", ",".join(codes))
        for index, code in enumerate(codes, start=1):
            db.execute("UPDATE countries SET sort_order = ? WHERE code = ?",
                       (index, code))
        print_fn(f"✅ Главные страны: {', '.join(codes)}; остальные — "
                 "в «🌍 Другие страны». Порядок меняется в админке → Страны.")
    else:
        db.set_setting("main_country_codes", "ALL")
        print_fn("✅ В главном меню все страны. Порядок и главные страны "
                 "настраиваются в админке → Страны / Настройки.")


def _legacy_wizard(db, physical: bool, input_fn, print_fn) -> bool:
    save_choice(db, physical)
    if physical:
        print_fn("✅ Физические товары/реальные услуги включены. "
                 "Для крипто-оплаты (BTC/USDT/TON через CryptoBot) "
                 "создайте приложение в @CryptoBot → Crypto Pay → "
                 "Create App и пропишите токен в .env как "
                 "CRYPTO_PAY_TOKEN (не в чат и не в git). Цифровые "
                 "карточки всё равно оплачиваются только Stars.")
    else:
        print_fn("✅ Только цифровые товары: оплата исключительно "
                 "Telegram Stars, крипта/карта принудительно выключены "
                 "(правила Telegram). Изменить можно в админке → "
                 "Настройки.")
    ask_countries(db, input_fn, print_fn)
    return physical


def run_wizard(db: Database, input_fn=input, print_fn=print) -> bool:
    print_fn("🛠 Мастер первой настройки")
    print_fn("Цифровые товары внутри Telegram оплачиваются только "
             "Telegram Stars — таковы правила Telegram.")
    slugs = list(BUSINESS_TEMPLATES)
    step = 1
    slug = ""
    while step <= TOTAL_STEPS:
        print_fn(f"\nШаг {step} из {TOTAL_STEPS}")
        if step == 1:
            for i, s in enumerate(slugs, start=1):
                print_fn(f"  {i}. {BUSINESS_TEMPLATES[s]['button']}")
            answer = str(input_fn(
                "Кто вы? Номер или название "
                "(пусто = 📍 Места/гид): ")).strip().lower()
            if answer in ("да", "yes", "y", "д"):
                return _legacy_wizard(db, True, input_fn, print_fn)
            if answer in ("нет", "no", "n", "н"):
                return _legacy_wizard(db, False, input_fn, print_fn)
            if answer == "":
                slug = "places"
            elif answer.isdigit() and 1 <= int(answer) <= len(slugs):
                slug = slugs[int(answer) - 1]
            elif answer in BUSINESS_TEMPLATES:
                slug = answer
            else:
                print_fn("Не понял. Введите номер из списка.")
                continue
            tpl = BUSINESS_TEMPLATES[slug]
            print_fn(f"✅ {tpl['button']}: {tpl['description']} "
                     f"Категории: {', '.join(tpl['default_categories'])}. "
                     f"Поля карточки: {', '.join(tpl['card_fields'])}.")
            step = 2
        elif step == 2:
            answer = str(input_fn(
                "Страны в главном меню по порядку, коды через запятую "
                "(например UA,AT,SK,DE; пусто = все; «назад» = назад): "
            )).strip()
            if answer.lower() == "назад":
                step = 1
                continue
            countries = db.countries(active_only=False)
            known = {c["code"] for c in countries}
            codes = [c.strip().upper() for c in answer.split(",")
                     if c.strip().upper() in known]
            if codes:
                db.set_setting("main_country_codes", ",".join(codes))
                for index, code in enumerate(codes, start=1):
                    db.execute("UPDATE countries SET sort_order = ? "
                               "WHERE code = ?", (index, code))
            else:
                db.set_setting("main_country_codes", "ALL")
            step = 3
        elif step == 3:
            tpl = BUSINESS_TEMPLATES[slug]
            if tpl["payment"] == "stars":
                print_fn("💳 Оплата: только Telegram Stars "
                         "(цифровые товары, правила Telegram).")
                db.set_setting("shop_currency", "XTR")
                step = 4
                continue
            answer = str(input_fn(
                "💳 Физические товары/услуги: оплата криптой/картой через "
                "провайдеров (CryptoBot и др.). Валюта цен "
                f"[{tpl['default_currency']}] (пусто = оставить, "
                "«назад» = назад): ")).strip()
            if answer.lower() == "назад":
                step = 2
                continue
            db.set_setting("shop_currency",
                           (answer or tpl["default_currency"]).upper()[:8])
            step = 4
        elif step == 4:
            answer = str(input_fn(
                "Название и логотип: «Название | https://логотип» "
                "(пусто = пропустить, «назад» = назад): ")).strip()
            if answer.lower() == "назад":
                step = 3
                continue
            if answer:
                name, _, logo = answer.partition("|")
                if name.strip():
                    db.set_setting("marketplace_name", name.strip()[:100])
                if logo.strip():
                    db.set_setting("logo_url", logo.strip()[:500])
            step = 5
        else:  # step 5: confirm
            print_fn(HIDE_WARNING)
            answer = str(input_fn(
                "Утвердить шаблон и скрыть лишнее? [да/нет/назад]: "
            )).strip().lower()
            if answer == "назад":
                step = 4
                continue
            if answer not in ("да", "yes", "y", "д", ""):
                print_fn("Отменено: шаблон не применён, ничего не скрыто.")
                return sells_physical(db)
            summary = apply_template(db, slug)
            print_fn(f"✅ Готово: шаблон «{BUSINESS_TEMPLATES[slug]['name']}», "
                     f"категорий {summary['categories']}, примеров "
                     f"{summary['examples_created']} (на модерации в "
                     "админке). Разделы можно вернуть в админка → "
                     "Настройки → Шаблон и разделы.")
            return sells_physical(db)
    return sells_physical(db)


def maybe_run_wizard(db: Database, interactive: bool) -> None:
    """Ask on first interactive launch; never block a server start."""
    if db.get_setting("setup_goods_done"):
        return
    if interactive:
        run_wizard(db)
    else:
        print("[setup] Тип бизнеса не выбран: по умолчанию места/цифровые "
              "(оплата Stars). Запустите мастер: python3 -m app.main setup "
              "или выберите шаблон в админке → Настройки.")
