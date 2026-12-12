"""Locate FTB Quests' inline strings without serializing unrelated SNBT."""

import json
import re

LEX = re.compile(
    r"""(?P<space>\s+|//[^\n]*|\#[^\n]*)|(?P<string>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|(?P<punct>[{}\[\],:])|(?P<word>[^\s{}\[\],:'"]+)"""
)
FIELDS = {'title', 'subtitle', 'description'}


def string_value(token):
    if token[0] != 'string':
        return token[1]
    text = token[1]
    try:
        return json.loads(text)
    except ValueError:
        return re.sub(r"""\\(['"\\])""", r'\1', text[1:-1])


def parse_tree(text):
    tokens = [(m.lastgroup, m[0], m.start(), m.end()) for m in LEX.finditer(text) if m.lastgroup != 'space']
    pos = 0

    def parse():
        nonlocal pos
        if pos >= len(tokens):
            raise ValueError('FTB 任务文件意外结束')
        tok = tokens[pos]
        pos += 1
        if tok[1] not in ('{', '['):
            return tok
        mapping = tok[1] == '{'
        result = {} if mapping else []
        end = '}' if mapping else ']'
        while pos < len(tokens) and tokens[pos][1] != end:
            if tokens[pos][1] == ',':
                pos += 1
                continue
            if mapping:
                key = string_value(tokens[pos])
                pos += 1
                if pos >= len(tokens) or tokens[pos][1] != ':':
                    raise ValueError(f'无法读取 FTB 字段 {key}')
                pos += 1
                result[key] = parse()
            else:
                result.append(parse())
        if pos == len(tokens):
            raise ValueError('FTB 文件括号不匹配')
        pos += 1
        return result

    tree = parse()
    if pos != len(tokens):
        raise ValueError('FTB 文件含有未识别的内容')
    return tree


def locate(text):
    def walk(node, prefix):
        if not isinstance(node, dict):
            return
        ident = node.get('id')
        if isinstance(ident, tuple):
            prefix += '/' + string_value(ident)
        for key, value in node.items():
            if key in FIELDS:
                values = value if isinstance(value, list) else [value]
                for i, part in enumerate(values):
                    if isinstance(part, tuple) and part[0] == 'string':
                        content = string_value(part)
                        if content.strip() and not re.fullmatch(r'\{[^{}]+\}', content):
                            yield f'{prefix}/{key}/{i}', content, part[2], part[3]
            elif isinstance(value, list) and key in {
                'quests',
                'tasks',
                'rewards',
                'chapter_groups',
                'groups',
            }:
                for i, child in enumerate(value):
                    if isinstance(child, dict):
                        anchor = key if 'id' in child else f'{key}/{i}'
                        yield from walk(child, prefix + '/' + anchor)

    yield from walk(parse_tree(text), 'quest')
