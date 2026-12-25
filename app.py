import traceback
import logging
from logging.handlers import RotatingFileHandler
import secrets
import time
import hashlib
import datetime

from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime
from functools import wraps
import os

import requests

from flask import Flask, render_template, request, redirect, session, jsonify, g
import sqlite3

app = Flask(__name__)
app.secret_key = secrets.token_hex(16)

# --- Погода: ключ OpenWeatherMap ---
OWM_API_KEY = "59f55dd1f5408012d959e6c40be844d1"
OWM_URL = "https://api.openweathermap.org/data/2.5/weather"

conn = sqlite3.connect('users.db', check_same_thread=False)
cur = conn.cursor()

cur.execute('''CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT,
            email TEXT,
            password TEXT,
            last_login text,
            role TEXT DEFAULT 'user'
)''')

admin_email = 'Test@gmal.com'
cur.execute("SELECT * FROM users WHERE email =?", [admin_email])
if not cur.fetchone():
    cur.execute("INSERT INTO users (name, email, password, role) VALUES (?, ?, ?, ?)",
                ['Администратор', admin_email, 'adminv=+./ioew920*kldx3hjv', 'admin'])

cur.execute('''CREATE TABLE IF NOT EXISTS posts(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT,
            content TEXT,
            user_id INTEGER,
            category_id INTEGER,
            FOREIGN KEY (user_id) REFERENCES users(id),
            FOREIGN KEY (category_id) REFERENCES categories(id)
)''')

cur.execute('''CREATE TABLE IF NOT EXISTS auth_tokens(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    token TEXT UNIQUE,
    expires_at TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id)
)''')

cur.execute('''CREATE TABLE IF NOT EXISTS categories(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL,
    description TEXT
)''')

default_categories = [
    ('Путешествия', 'Статьи о путешествии'),
    ('Кулинария', 'Рецепты и кулинарные советы'),
    ('Музыка', 'Новые релизы и альбомы'),
    ('Велоспорт', 'Обслуживание велосипедов'),
    ('Ремонт техники', 'Ремонт и диагностика'),
]
for category in default_categories:
    cur.execute('INSERT OR IGNORE INTO categories(name, description) VALUES (?, ?)', category)
conn.commit()

# --- Логирование ---
if not os.path.exists('logs'):
    os.mkdir('logs')

file_handler = RotatingFileHandler(
    'logs/blog.log',
    maxBytes=10240,
    backupCount=10,
    encoding='utf-8'
)
file_handler.setFormatter(logging.Formatter(
    '%(asctime)s %(levelname)s: %(message)s [in %(pathname)s:%(lineno)d]'
))
file_handler.setLevel(logging.INFO)
app.logger.addHandler(file_handler)
app.logger.setLevel(logging.INFO)
app.logger.info('Блог запущен')


# ============================================
# ПОГОДА
# ============================================
def get_weather(city="Москва"):
    """Получает текущую погоду через OpenWeatherMap. Возвращает dict или None."""
    if not OWM_API_KEY:
        app.logger.error("OWM_API_KEY не задан")
        return None

    params = {
        "q": city,
        "appid": OWM_API_KEY,
        "units": "metric",
        "lang": "ru",
    }
    try:
        response = requests.get(OWM_URL, params=params, timeout=5)
        if response.status_code != 200:
            app.logger.warning(
                f"OpenWeatherMap вернул {response.status_code} для города '{city}'"
            )
            return None

        data = response.json()
        return {
            "city": data.get("name", city),
            "temp": round(data["main"]["temp"], 1),
            "feels_like": round(data["main"]["feels_like"], 1),
            "humidity": data["main"]["humidity"],
            "wind": data["wind"]["speed"],
            "desc": data["weather"][0]["description"].capitalize(),
            "icon": data["weather"][0]["icon"],
        }
    except Exception as e:
        app.logger.error(f"Ошибка запроса погоды: {e}")
        return None


# ============================================
# УТИЛИТЫ БД
# ============================================
def get_all_categories():
    cur.execute('SELECT * FROM categories ORDER BY name')
    return cur.fetchall()


def search_posts(query):
    search_pattern = f'%{query}%'
    cur.execute('''SELECT posts.*, users.name, categories.name as category_name
                   FROM posts 
                   JOIN users ON posts.user_id = users.id
                   LEFT JOIN categories ON posts.category_id = categories.id
                   WHERE posts.title LIKE ? OR posts.content LIKE ?
                   ''',
                [search_pattern, search_pattern])
    return cur.fetchall()


def get_posts_paginated(page=1, per_page=5):
    offset = (page - 1) * per_page
    cur.execute('''
    SELECT posts.*, users.name, categories.name as category_name
    FROM posts
    JOIN users ON posts.user_id = users.id
    LEFT JOIN categories ON posts.category_id = categories.id
    LIMIT ? OFFSET ?
    ''', [per_page, offset])
    return cur.fetchall()


def get_posts_by_category(category_id):
    cur.execute('''SELECT posts.*, users.name, categories.name as category_name
                   FROM posts 
                   JOIN users ON posts.user_id = users.id
                   LEFT JOIN categories ON posts.category_id = categories.id
                   WHERE posts.category_id = ? 
                   ''',
                [category_id])
    return cur.fetchall()


def get_posts_by_user(user_id):
    cur.execute('SELECT * FROM posts WHERE user_id = ?', [user_id])
    return cur.fetchall()


def add_user(name, email, password):
    hashed_password = generate_password_hash(password)
    cur.execute('INSERT INTO users(name, email, password) VALUES (?, ?, ?)', [name, email, hashed_password])
    conn.commit()


def add_new_post(title, content, user_id, category_id):
    cur.execute('INSERT INTO posts(title, content, user_id, category_id) VALUES (?, ?, ?, ?)',
                [title, content, user_id, category_id])
    conn.commit()
    app.logger.info('Был добавлен новый пост')


def create_auth_token(user_id, remember=False):
    token = secrets.token_hex(32)
    if remember:
        expires_at = time.time() + 30 * 24 * 60 * 60
    else:
        expires_at = time.time() + 60 * 60
    cur.execute('INSERT INTO auth_tokens(user_id, token, expires_at) VALUES (?, ?, ?)',
                [user_id, token, expires_at])
    conn.commit()
    return token


def validate_auth_token(token):
    cur.execute('SELECT user_id FROM auth_tokens WHERE token = ? AND expires_at > ?',
                [token, time.time()])
    result = cur.fetchone()
    if result:
        return result[0]
    return None


def update_last_login(user_id):
    cur.execute('UPDATE users SET last_login = ? WHERE id = ?', [datetime.now(), user_id])
    conn.commit()


def get_all_users():
    cur.execute('SELECT * FROM users')
    return cur.fetchall()


def get_user_by_id(user_id):
    cur.execute('SELECT * FROM users WHERE id = ?', [user_id])
    return cur.fetchone()


def get_user_by_email(email):
    cur.execute('SELECT * FROM users WHERE email = ?', [email])
    return cur.fetchone()


def delete_auth_token(token):
    cur.execute('DELETE FROM auth_tokens WHERE token = ?', [token])
    conn.commit()


def update_post(post_id, title, content, category_id):
    """Обновляет данные поста"""
    cur.execute('''
        UPDATE posts
        SET title = ?, content = ?, category_id = ?
        WHERE id = ?
    ''', [title, content, category_id, post_id])
    conn.commit()


# ============================================
# АВТОРИЗАЦИЯ / ПРАВА
# ============================================
@app.before_request
def check_auth():
    if 'user_id' not in session:
        token = request.cookies.get('auth_token')
        if token:
            user_id = validate_auth_token(token)
            if user_id:
                user = get_user_by_id(user_id)
                if user:
                    session['user_id'] = user[0]
                    session['user_name'] = user[1]


def is_admin(user_id):
    if not user_id:
        return False
    cur.execute("SELECT role FROM users WHERE id = ?", [user_id])
    result = cur.fetchone()
    return result and result[0] == 'admin'


def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not session.get('user_id'):
            app.logger.warning('Попытка доступа к админ-панели без авторизации')
            return redirect('/login/')

        if not is_admin(session.get('user_id')):
            app.logger.warning(
                f'Попытка несанкционированного доступа к админ-панели '
                f'пользователем {session.get("user_id")}'
            )
            return render_template('403.html'), 403

        return f(*args, **kwargs)
    return decorated_function


def get_current_user_role():
    user_id = session.get('user_id')
    if not user_id:
        return None
    cur.execute("SELECT role FROM users WHERE id = ?", [user_id])
    result = cur.fetchone()
    return result[0] if result else None


def api_auth_required(f):
    """Декоратор для проверки аутентификации в API (Bearer-токен)"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        auth_header = request.headers.get('Authorization')
        if not auth_header:
            return jsonify({'error': 'Требуется аутентификация'}), 401
        if not auth_header.startswith('Bearer '):
            return jsonify({'error': 'Неверный формат токена'}), 401
        token = auth_header[7:]
        user_id = validate_auth_token(token)
        if not user_id:
            return jsonify({'error': 'Недействительный токен'}), 401
        g.current_user_id = user_id
        return f(*args, **kwargs)
    return decorated_function


def api_admin_required(f):
    """Декоратор для проверки прав администратора в API"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not hasattr(g, 'current_user_id'):
            return jsonify({'error': 'Требуется аутентификация'}), 401
        if not is_admin(g.current_user_id):
            return jsonify({'error': 'Недостаточно прав'}), 403
        return f(*args, **kwargs)
    return decorated_function


# ============================================
# РОУТЫ САЙТА
# ============================================
@app.route('/logout')
def logout():
    token = request.cookies.get('auth_token')
    if token:
        app.logger.info('Пользователь вышел из системы')
        delete_auth_token(token)
    session.clear()
    response = redirect('/')
    response.set_cookie('auth_token', '', expires=0)
    return response


@app.route('/search')
def search():
    query = request.args.get('q', '')
    if query:
        posts = search_posts(query)
        return render_template('main.html',
                               posts=posts,
                               users=get_all_users(),
                               user_name=session.get('user_name'),
                               search_query=query)
    return redirect('/')


@app.route('/profile/')
def profile():
    return render_template('profile.html')


@app.route('/')
def main():
    page = request.args.get('page', 1, type=int)
    per_page = 5

    cur.execute('SELECT COUNT(*) FROM posts')
    total_posts = cur.fetchone()[0]

    posts = get_posts_paginated(page, per_page)
    users = get_all_users()
    total_pages = (total_posts + per_page - 1) // per_page

    user_name = session.get('user_name')
    user_role = None
    if 'user_id' in session:
        user_role = get_current_user_role()

    # Погода
    city = request.args.get('city', 'Москва')
    weather_data = get_weather(city)

    return render_template('main.html',
                           posts=posts,
                           users=users,
                           user_name=user_name,
                           user_role=user_role,
                           weather=weather_data,
                           current_page=page,
                           total_pages=total_pages,
                           per_page=per_page)


@app.route('/register/', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        name = request.form.get('name')
        email = request.form.get('email')
        password = request.form.get('password')
        user = get_user_by_email(email)

        if user is None:
            app.logger.info('Пользователь зарегистрирован в системе')
            add_user(name, email, password)
            return redirect('/profile/')
        else:
            print('Такой пользователь уже есть')

    return render_template('register.html')


@app.route('/login/', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        email = request.form.get('email')
        password = request.form.get('password')
        remember = request.form.get('remember')
        user = get_user_by_email(email)

        if user is None:
            return render_template('login.html', message="Нет такой почты")

        if check_password_hash(user[3], password):
            app.logger.info('Пользователь зашел в систему')
            session['user_id'] = user[0]
            session['user_name'] = user[1]
            session['user_email'] = user[2]
            update_last_login(user[0])
            if remember:
                token = create_auth_token(user[0], remember=True)
                response = redirect(f'/user/{user[0]}')
                response.set_cookie('auth_token', token, max_age=30 * 24 * 60 * 60)
            else:
                response = redirect(f'/user/{user[0]}')
            return response
        else:
            app.logger.warning('Пользователь неправильно ввёл пароль')
            return render_template('login.html', message="Пароль неверный")

    return render_template('login.html')


@app.route('/add_post', methods=['GET', 'POST'])
def add_post():
    if request.method == 'POST':
        title = request.form.get('title')
        content = request.form.get('content')
        category_id = request.form.get('category')
        if 'user_id' in session:
            user_id = session['user_id']
        else:
            return redirect('/login/')
        add_new_post(title, content, user_id, category_id)
    categories = get_all_categories()
    return render_template('new_post.html', categories=categories)


@app.route('/user/<int:user_id>')
def user_page(user_id):
    user = get_user_by_id(user_id)
    posts = get_posts_by_user(user_id)
    if user:
        return render_template('user_page.html', user=user, posts=posts)
    return "Пользователь не найден", 404


# ============================================
# ОШИБКИ
# ============================================
@app.errorhandler(404)
def page_not_found(e):
    app.logger.info('Произошла ошибка 404')
    return render_template('404.html'), 404


@app.errorhandler(500)
def error_500(e):
    return render_template('500.html'), 500


@app.errorhandler(403)
def error_403(e):
    return render_template('403.html'), 403


@app.route('/test_500')
def test_500():
    app.logger.info('Произошла ошибка 500')
    raise Exception("Это тестовая ошибка 500!")


@app.route('/test_403')
def test_403():
    app.logger.info('Произошла ошибка 403')
    raise Exception("Это тестовая ошибка 403!")


# ============================================
# АДМИНКА
# ============================================
@app.route('/admin')
@admin_required
def admin_dashboard():
    try:
        cur.execute("SELECT COUNT(*) FROM users")
        user_count = cur.fetchone()[0]

        cur.execute("SELECT COUNT(*) FROM posts")
        post_count = cur.fetchone()[0]

        cur.execute("SELECT COUNT(*) FROM categories")
        category_count = cur.fetchone()[0]

        app.logger.info(f'Админ-панель открыта пользователем {session.get("user_id")}')
        return render_template('admin_dashboard.html',
                               user_count=user_count,
                               post_count=post_count,
                               category_count=category_count,
                               user_name=session.get('user_name'))
    except Exception as e:
        app.logger.error(f'Ошибка в админ-панели: {e}')
        return render_template('500.html'), 500


@app.route('/admin/users')
@admin_required
def admin_users():
    try:
        page = request.args.get('page', 1, type=int)
        per_page = 10
        offset = (page - 1) * per_page

        cur.execute('''
            SELECT id, name, email, role
            FROM users 
            ORDER BY id DESC 
            LIMIT ? OFFSET ?
        ''', [per_page, offset])
        users = cur.fetchall()

        cur.execute("SELECT COUNT(*) FROM users")
        total_users = cur.fetchone()[0]
        total_pages = (total_users + per_page - 1) // per_page

        return render_template('admin_users.html',
                               users=users,
                               current_page=page,
                               total_pages=total_pages,
                               user_name=session.get('user_name'))
    except Exception as e:
        app.logger.error(f'Ошибка в управлении пользователями: {e}')
        return render_template('500.html'), 500


@app.route('/admin/posts')
@admin_required
def admin_posts():
    try:
        page = request.args.get('page', 1, type=int)
        per_page = 10
        offset = (page - 1) * per_page

        cur.execute('''
            SELECT posts.*, users.name as author_name, categories.name as category_name
            FROM posts 
            LEFT JOIN users ON posts.user_id = users.id
            LEFT JOIN categories ON posts.category_id = categories.id
            ORDER BY posts.id DESC
            LIMIT ? OFFSET ?
        ''', [per_page, offset])
        posts = cur.fetchall()

        cur.execute("SELECT COUNT(*) FROM posts")
        total_posts = cur.fetchone()[0]
        total_pages = (total_posts + per_page - 1) // per_page

        return render_template('admin_posts.html',
                               posts=posts,
                               current_page=page,
                               total_pages=total_pages,
                               user_name=session.get('user_name'))
    except Exception as e:
        app.logger.error(f'Ошибка в управлении постами: {e}')
        return render_template('500.html'), 500


@app.route('/admin/post/delete/<int:post_id>')
@admin_required
def admin_delete_post(post_id):
    try:
        cur.execute("SELECT title, user_id FROM posts WHERE id = ?", [post_id])
        post = cur.fetchone()
        if not post:
            app.logger.warning(f'Попытка удаления несуществующего поста {post_id}')
            return render_template('404.html'), 404

        cur.execute("DELETE FROM posts WHERE id = ?", [post_id])
        conn.commit()

        app.logger.info(f'Администратор {session["user_id"]} удалил пост {post_id}')
        return redirect('/admin/posts')
    except Exception as e:
        app.logger.error(f'Ошибка при удалении поста {post_id}: {e}')
        return render_template('500.html'), 500


@app.route('/admin/post/edit/<int:post_id>', methods=['GET', 'POST'])
@admin_required
def admin_edit_post(post_id):
    try:
        cur.execute('''
            SELECT posts.*, categories.name as category_name
            FROM posts 
            LEFT JOIN categories ON posts.category_id = categories.id
            WHERE posts.id = ?
        ''', [post_id])
        post = cur.fetchone()

        if not post:
            app.logger.warning(f'Попытка редактирования несуществующего поста {post_id}')
            return render_template('404.html'), 404

        if request.method == 'POST':
            title = request.form.get('title')
            content = request.form.get('content')
            category_id = request.form.get('category')
            update_post(post_id, title, content, category_id)
            app.logger.info(f'Администратор {session["user_id"]} отредактировал пост {post_id}')
            return redirect('/admin/posts')

        categories = get_all_categories()
        return render_template('admin_edit_post.html',
                               post=post,
                               categories=categories,
                               user_name=session.get('user_name'))
    except Exception as e:
        app.logger.error(f'Ошибка при редактировании поста {post_id}: {e}')
        return render_template('500.html'), 500


# ============================================
# API v1: ПОСТЫ
# ============================================
cache = {}


def get_cached_posts(page, per_page, category_id=None, sort_by='created_at',
                     order='desc', search_query=None):
    cache_key = f'posts_{page}_{per_page}_{category_id}_{sort_by}_{order}_{search_query}'
    if cache_key in cache:
        cached_data, timestamp = cache[cache_key]
        if time.time() - timestamp < 60:
            return cached_data

    offset = (page - 1) * per_page
    query = '''
        SELECT posts.*, users.name, categories.name as category_name
        FROM posts 
        JOIN users ON posts.user_id = users.id
        LEFT JOIN categories ON posts.category_id = categories.id
    '''
    params = []
    conditions = []

    if category_id:
        conditions.append('posts.category_id = ?')
        params.append(category_id)

    if search_query:
        conditions.append('(posts.title LIKE ? OR posts.content LIKE ?)')
        search_pattern = f'%{search_query}%'
        params.extend([search_pattern, search_pattern])

    if conditions:
        query += ' WHERE ' + ' AND '.join(conditions)

    # Сортировка по белому списку
    sort_column = {
        'created_at': 'posts.id',
        'id': 'posts.id',
        'title': 'posts.title',
    }.get(sort_by, 'posts.id')
    order_sql = 'ASC' if str(order).lower() == 'asc' else 'DESC'
    query += f' ORDER BY {sort_column} {order_sql}'

    query += ' LIMIT ? OFFSET ?'
    params.extend([per_page, offset])

    cur.execute(query, params)
    posts = cur.fetchall()
    cache[cache_key] = (posts, time.time())
    return posts

@app.route('/api/v1/posts', methods=['POST'])
@api_auth_required
def api_v1_create_post():
    """API для создания нового поста"""
    try:
        data = request.get_json()        
        if not data:
            return jsonify({'success': False, 'error': 'Нет данных'}), 400       
        title = data.get('title')
        content = data.get('content')
        category_id = data.get('category_id')        
        if not title or not content:
            return jsonify({'success': False, 'error': 'Заголовок и содержание обязательны'}), 400        
        if category_id:
            cur.execute('SELECT id FROM categories WHERE id = ?', [category_id])
            if not cur.fetchone():
                return jsonify({'success': False, 'error': 'Категория не найдена'}), 404        
        add_new_post(title, content, g.current_user_id, category_id)        
        cur.execute('SELECT last_insert_rowid()')
        post_id = cur.fetchone()[0]        
        log_notification(g.current_user_id, 'api_new_post', 
                        f'Создан пост через API: "{title}"')        
        app.logger.info(f'Создан новый пост через API: {post_id} пользователем {g.current_user_id}')        
        return jsonify({
            'success': True,
            'data': {
                'id': post_id,
                'title': title,
                'content': content,
                'category_id': category_id,
                'author_id': g.current_user_id
            },
            'message': 'Пост успешно создан'
        }), 201
    except Exception as e:
        app.logger.error(f'Ошибка в API v1/posts (POST): {e}')
        return jsonify({'success': False, 'error': 'Внутренняя ошибка сервера'}), 500

@app.route('/api/v1/login', methods=['POST'])
def api_v1_login():
    """API для входа и получения токена"""
    try:
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'Нет данных'}), 400
        email = data.get('email')
        password = data.get('password')
        if not email or not password:
            return jsonify({'success': False, 'error': 'Email и пароль обязательны'}), 400
        user = get_user_by_email(email)
        if not user:
            return jsonify({'success': False, 'error': 'Пользователь не найден'}), 404
        if user[3] != password:
            return jsonify({'success': False, 'error': 'Неверный пароль'}), 401
        token = create_auth_token(user[0], remember=True)
        update_last_login(user[0])
        log_notification(user[0], 'api_login', 'Пользователь вошел через API')
        return jsonify({
            'success': True,
            'data': {
                'user': {
                    'id': user[0],
                    'name': user[1],
                    'email': user[2],
                    'role': user[5] if len(user) > 5 else 'user'
                },
                'token': token,
                'expires_in': 30 * 24 * 60 * 60
            }
        })
    except Exception as e:
        app.logger.error(f'Ошибка в API v1/login: {e}')
        return jsonify({'success': False, 'error': 'Внутренняя ошибка сервера'}), 500

@app.route('/api/v1/posts/<int:post_id>', methods=['GET'])
def api_v1_get_post(post_id):
    """API для получения конкретного поста"""
    try:
        cur.execute('''
            SELECT posts.*, users.name, categories.name as category_name
            FROM posts 
            JOIN users ON posts.user_id = users.id
            LEFT JOIN categories ON posts.category_id = categories.id
            WHERE posts.id = ?
        ''', [post_id])
        post = cur.fetchone()
        if not post:
            return jsonify({'success': False, 'error': 'Пост не найден'}), 404
        post_data = {
            'id': post[0],
            'title': post[1],
            'content': post[2],
            'author_id': post[3],
            'author_name': post[6],
            'category_id': post[4],
            'category_name': post[7] if post[7] else 'Без категории'
            
        }
        return jsonify({'success': True, 'data': post_data})
    except Exception as e:
        app.logger.error(f'Ошибка в API v1/posts/{post_id}: {e}')
        return jsonify({'success': False, 'error': 'Внутренняя ошибка сервера'}), 500


@app.route('/api/v1/posts', methods=['GET'])
def api_v1_posts():
    try:
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 10, type=int)
        category_id = request.args.get('category_id', type=int)
        sort_by = request.args.get('sort_by', 'created_at')
        order = request.args.get('order', 'desc')
        search_query = request.args.get('q')

        posts = get_cached_posts(page, per_page, category_id, sort_by, order, search_query)

        posts_list = []
        for post in posts:
            posts_list.append({
                'id': post[0],
                'title': post[1],
                'content': post[2],
                'author_id': post[3],
                'author_name': post[6],
                'category_id': post[4],
                'category_name': post[7] if post[7] else 'Без категории',
                'excerpt': post[2][:150] + '...' if len(post[2]) > 150 else post[2],
            })

        cur.execute('SELECT COUNT(*) FROM posts')
        total = cur.fetchone()[0]

        return jsonify({
            'success': True,
            'data': posts_list,
            'pagination': {
                'page': page,
                'per_page': per_page,
                'total': total,
                'total_pages': (total + per_page - 1) // per_page,
            },
            'filters': {
                'category_id': category_id,
                'sort_by': sort_by,
                'order': order,
                'search': search_query,
            }
        })
    except Exception as e:
        app.logger.error(f'Ошибка в API v1/posts: {e}')
        return jsonify({'success': False, 'error': 'Внутренняя ошибка сервера'}), 500


# ============================================
# API v1: КАТЕГОРИИ
# ============================================
categories_cache = {}


def get_cached_categories(page, per_page, search_query=None,
                          sort_by='name', order='asc'):
    """Возвращает (rows, total). rows = [(id, name, description, posts_count), ...]"""
    cache_key = f'cats_{page}_{per_page}_{search_query}_{sort_by}_{order}'
    if cache_key in categories_cache:
        cached_data, timestamp = categories_cache[cache_key]
        if time.time() - timestamp < 60:
            return cached_data

    offset = (page - 1) * per_page
    where_sql = ''
    params = []

    if search_query:
        where_sql = ' WHERE (c.name LIKE ? OR c.description LIKE ?)'
        pattern = f'%{search_query}%'
        params.extend([pattern, pattern])

    sort_column = {
        'name': 'c.name',
        'posts_count': 'posts_count',
        'id': 'c.id',
    }.get(sort_by, 'c.name')
    order_sql = 'ASC' if str(order).lower() == 'asc' else 'DESC'

    # total
    cur.execute(f'SELECT COUNT(*) FROM categories c{where_sql}', params)
    total = cur.fetchone()[0]

    # данные
    data_sql = f'''
        SELECT c.id, c.name, c.description,
               (SELECT COUNT(*) FROM posts p WHERE p.category_id = c.id) AS posts_count
        FROM categories c
        {where_sql}
        ORDER BY {sort_column} {order_sql}
        LIMIT ? OFFSET ?
    '''
    cur.execute(data_sql, params + [per_page, offset])
    rows = cur.fetchall()

    categories_cache[cache_key] = ((rows, total), time.time())
    return rows, total


@app.route('/api/v1/categories', methods=['GET'])
def api_v1_categories():
    """
    Список категорий с количеством постов.
    Параметры: page, per_page, q, sort_by (name|posts_count|id), order (asc|desc)
    """
    try:
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 20, type=int)
        search_query = request.args.get('q')
        sort_by = request.args.get('sort_by', 'name')
        order = request.args.get('order', 'asc')

        if page < 1:
            page = 1
        if per_page < 1 or per_page > 100:
            per_page = 20
        if sort_by not in ('name', 'posts_count', 'id'):
            sort_by = 'name'
        if order.lower() not in ('asc', 'desc'):
            order = 'asc'

        categories, total = get_cached_categories(
            page, per_page, search_query, sort_by, order
        )

        data = [{
            'id': c[0],
            'name': c[1],
            'description': c[2] or '',
            'posts_count': c[3],
        } for c in categories]

        return jsonify({
            'success': True,
            'data': data,
            'pagination': {
                'page': page,
                'per_page': per_page,
                'total': total,
                'total_pages': (total + per_page - 1) // per_page,
            },
            'filters': {
                'sort_by': sort_by,
                'order': order,
                'search': search_query,
            }
        })
    except Exception as e:
        app.logger.error(f'Ошибка в API v1/categories: {e}')
        return jsonify({'success': False, 'error': 'Внутренняя ошибка сервера'}), 500


@app.route('/api/v1/categories/<int:category_id>', methods=['GET'])
def api_v1_category_detail(category_id):
    """Детали категории + последние 5 постов в ней."""
    try:
        cur.execute('''
            SELECT c.id, c.name, c.description,
                   (SELECT COUNT(*) FROM posts p WHERE p.category_id = c.id) AS posts_count
            FROM categories c
            WHERE c.id = ?
        ''', [category_id])
        row = cur.fetchone()
        if not row:
            return jsonify({'success': False, 'error': 'Категория не найдена'}), 404

        cur.execute('''
            SELECT posts.id, posts.title, users.name
            FROM posts
            JOIN users ON posts.user_id = users.id
            WHERE posts.category_id = ?
            ORDER BY posts.id DESC
            LIMIT 5
        ''', [category_id])
        recent_posts = [
            {'id': p[0], 'title': p[1], 'author_name': p[2]}
            for p in cur.fetchall()
        ]

        return jsonify({
            'success': True,
            'data': {
                'id': row[0],
                'name': row[1],
                'description': row[2] or '',
                'posts_count': row[3],
                'recent_posts': recent_posts,
            }
        })
    except Exception as e:
        app.logger.error(f'Ошибка в API v1/categories/{category_id}: {e}')
        return jsonify({'success': False, 'error': 'Внутренняя ошибка сервера'}), 500


@app.route('/api/v1/categories', methods=['POST'])
@api_auth_required
@api_admin_required
def api_v1_category_create():
    """Создание категории. Только для админа (Bearer-токен)."""
    data = request.get_json(silent=True) or {}
    name = (data.get('name') or '').strip()
    description = (data.get('description') or '').strip()

    if not name:
        return jsonify({'success': False, 'error': 'Поле name обязательно'}), 400

    try:
        cur.execute('INSERT INTO categories(name, description) VALUES (?, ?)',
                    [name, description])
        conn.commit()
        categories_cache.clear()
        return jsonify({
            'success': True,
            'data': {'id': cur.lastrowid, 'name': name, 'description': description}
        }), 201
    except sqlite3.IntegrityError:
        return jsonify({'success': False, 'error': 'Категория с таким именем уже существует'}), 409
    except Exception as e:
        app.logger.error(f'Ошибка создания категории: {e}')
        return jsonify({'success': False, 'error': 'Внутренняя ошибка сервера'}), 500


@app.route('/api/v1/categories/<int:category_id>', methods=['DELETE'])
@api_auth_required
@api_admin_required
def api_v1_category_delete(category_id):
    """Удаление категории. Только для админа. Нельзя, если есть посты."""
    try:
        cur.execute('SELECT COUNT(*) FROM posts WHERE category_id = ?', [category_id])
        if cur.fetchone()[0] > 0:
            return jsonify({
                'success': False,
                'error': 'Нельзя удалить категорию, в которой есть посты'
            }), 409

        cur.execute('DELETE FROM categories WHERE id = ?', [category_id])
        if cur.rowcount == 0:
            return jsonify({'success': False, 'error': 'Категория не найдена'}), 404
        conn.commit()
        categories_cache.clear()
        return jsonify({'success': True})
    except Exception as e:
        app.logger.error(f'Ошибка удаления категории {category_id}: {e}')
        return jsonify({'success': False, 'error': 'Внутренняя ошибка сервера'}), 500


# ============================================
# ЗАПУСК
# ============================================
if __name__ == '__main__':
    app.run(debug=True)