"""Сброс пароля админа. Чаты, проекты и файлы не трогает.

Запуск: python -m server.reset_password   (на Windows: reset_password.bat)
Новый пароль вводишь в окне. Если просто нажать Enter, возьмётся ADMIN_PASSWORD из .env.
Закрой окно run.bat перед сбросом и запусти его снова после.
"""
import getpass
import sys

from . import auth, config, db


def main() -> int:
    user = config.ADMIN_USER.strip().lower()
    print(f"Сброс пароля для пользователя: {user}")
    print("Введи новый пароль (не короче 8 символов). Символы на экране не видны, это нормально.")
    print("Нажми просто Enter, чтобы взять пароль из ADMIN_PASSWORD в .env.")
    pw = getpass.getpass("Новый пароль: ")
    if not pw:
        pw = config.ADMIN_PASSWORD
        if not pw:
            print("В .env нет ADMIN_PASSWORD, а пароль не введён. Ничего не изменено.")
            return 1
        print("Беру пароль из .env.")
    else:
        if getpass.getpass("Повтори пароль: ") != pw:
            print("Пароли не совпали. Ничего не изменено.")
            return 1
    if len(pw) < 8:
        print("Пароль короче 8 символов. Ничего не изменено.")
        return 1

    row = db.q1("SELECT id FROM users WHERE username = ?", (user,))
    if row:
        db.ex("UPDATE users SET pw_hash = ?, role = 'admin' WHERE id = ?", (auth.hash_password(pw), row["id"]))
        db.ex("DELETE FROM sessions WHERE user_id = ?", (row["id"],))
    else:
        db.ex(
            "INSERT INTO users(id, username, pw_hash, role, created_at) VALUES (?,?,?,?,?)",
            (db.new_id(), user, auth.hash_password(pw), "admin", db.now()),
        )
    print(f"Готово. Входи с логином {user} и новым паролем. Чаты и проекты на месте.")
    print("Запусти run.bat снова.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
