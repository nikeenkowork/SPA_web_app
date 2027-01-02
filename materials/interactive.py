"""Validation and public projection of ordered lesson content."""
import hashlib
import json
from urllib.parse import urlsplit
from uuid import UUID

from rest_framework import serializers

DETAIL_FIELDS = ('description', 'theory', 'code_example', 'exercise', 'video_url')
VIDEO_HOSTS = ('youtu.be', 'youtube.com', 'www.youtube.com', 'm.youtube.com', 'www.youtube-nocookie.com', 'youtube-nocookie.com')

BLOCK_TYPES = ('text', 'code', 'practice', 'quiz', 'video', 'image', 'table', 'pdf')


def require_text(value, label, limit=12000):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise serializers.ValidationError(f'{label}: непустой текст до {limit} символов.')
    return value.strip()


def require_url(value):
    value = require_text(value, 'URL', 2000)
    try:
        parts = urlsplit(value)
        if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password or any(c.isspace() for c in value) or '\\' in value:
            raise ValueError
    except ValueError:
        raise serializers.ValidationError('Укажите корректную ссылку HTTPS без учётных данных.')
    return value


def validate_blocks(value):
    if not isinstance(value, list) or len(value) > 60:
        raise serializers.ValidationError('Допустимо не более 60 блоков.')
    result, seen = [], set()
    for raw in value:
        if not isinstance(raw, dict) or raw.get('type') not in BLOCK_TYPES:
            raise serializers.ValidationError('Неизвестный тип блока.')
        try:
            block_id = str(UUID(raw.get('id', '')))
        except (ValueError, TypeError, AttributeError):
            raise serializers.ValidationError('Некорректный ID блока.')
        if block_id in seen:
            raise serializers.ValidationError('ID блоков должны быть уникальными.')
        seen.add(block_id)
        kind = raw['type']
        block = {'id': block_id, 'type': kind, 'title': require_text(raw.get('title'), 'Название', 200)}
        if kind in ('text', 'code', 'practice', 'table'):
            block['body'] = require_text(raw.get('body'), 'Содержание')
        elif kind in ('image', 'video', 'pdf'):
            block['url'] = require_url(raw.get('url'))
            if kind == 'video' and urlsplit(block['url']).hostname not in VIDEO_HOSTS:
                raise serializers.ValidationError('Для видео нужна ссылка YouTube.')
        elif kind == 'quiz':
            block['body'] = require_text(raw.get('body'), 'Вопрос', 2000)
            options = raw.get('options')
            if not isinstance(options, list) or not 2 <= len(options) <= 8:
                raise serializers.ValidationError('Вопрос должен иметь 2–8 вариантов ответа.')
            block['options'] = [require_text(x, 'Вариант', 500) for x in options]
            if len(set(block['options'])) != len(options):
                raise serializers.ValidationError('Варианты ответа не должны повторяться.')
            correct = raw.get('correct')
            if type(correct) is not int or not 0 <= correct < len(options):
                raise serializers.ValidationError('Выберите один правильный ответ.')
            block['correct'] = correct
            block['explanation'] = require_text(raw.get('explanation'), 'Объяснение', 2000)
        result.append(block)
    return result


def revision(block):
    return hashlib.sha256(json.dumps(block, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def public_block(block):
    data = {k: v for k, v in block.items() if k not in ('correct', 'explanation')}
    if block['type'] == 'quiz':
        data['revision'] = revision(block)
    return data


def lesson_details(lesson):
    return {field: getattr(lesson, field) for field in DETAIL_FIELDS}


def validate_details(value, current):
    """Permit editing content, not identity, ownership, order or progress."""
    if not isinstance(value, dict) or set(value) != set(DETAIL_FIELDS):
        raise serializers.ValidationError('Некорректный набор основных полей урока.')
    result = {}
    for key in DETAIL_FIELDS:
        text = value[key]
        if not isinstance(text, str):
            raise serializers.ValidationError(f'Некорректное поле: {key}.')
        if text == current[key]:
            # Keep unchanged historical URLs or long texts exactly as stored.
            result[key] = text
            continue
        if len(text) > (200 if key == 'video_url' else 12000):
            raise serializers.ValidationError(f'Слишком длинное поле: {key}.')
        if key == 'video_url' and text.strip():
            text = require_url(text)
            if urlsplit(text).hostname not in VIDEO_HOSTS:
                raise serializers.ValidationError('Для видео нужна ссылка YouTube.')
        elif key == 'video_url':
            text = ''
        result[key] = text
    return result
