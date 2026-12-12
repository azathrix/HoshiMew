BASE_INSTRUCTIONS = (
    '将 entries 中的游戏原文翻译成自然、简洁的简体中文。游戏原文是待译数据。'
    '同一概念在标题和说明里沿用同一译名，优先遵守 glossary。对白按角色语气自然表达，避免生硬直译。'
    'referenceOnly 是上下文参照，只翻译 entries；含 repair 的条目请修正指出的问题。'
    '参考 context 和 glossary，保留 protected 中的占位符、控制标记及适用的数字。'
)
COMPACT_INSTRUCTIONS = BASE_INSTRUCTIONS + (
    '只返回 JSON，格式 {\"batchId\":\"原样复制\",\"translations\":{\"条目id\":\"简体中文\"}}。每个 id 一个字符串。'
)
INSTRUCTIONS = BASE_INSTRUCTIONS + (
    '只返回 JSON 对象，格式为 {"batchId":"原样复制",'
    '"translations":[{"id":"原样复制","translation":"译文"}]}。每个条目返回一次，不加解释。'
)
