"""Keep device compatibility separate from unconfirmed data-access decisions."""
import re

PHONE = re.compile(r"手机|移动端|mobile|phone", re.I)
COMPUTER = re.compile(r"电脑|桌面端|计算机|desktop|computer|\bpc\b", re.I)
APP = re.compile(r"网站|站点|页面|网页|工具|程序|应用|系统|界面|数据|刷新|\b(?:app|web|site|browser|data|tool|refresh)\b", re.I)
DEVICE_SHARED = re.compile(
    r"跨设备.{0,8}(同步|共享|访问)|多端.{0,8}(同步|共享)|"
    r"(同步|共享).{0,8}(数据|记录|账本|进度)|同一份.{0,5}(数据|记录|账本)|"
    r"(局域网|远程).{0,8}(访问|可用|共享|连接)|"
    r"(?:sync|share).{0,30}(?:data|records|across devices)|"
    r"(?:lan|remote)[ -]access", re.I)
UNDECIDED = re.compile(r"是否|要不要|没决定|未定|不确定|不要|不用|不需要|不希望|仅讨论|先问|"
                       r"\b(?:whether|not|do not|without|undecided)\b", re.I)
NETWORK_EXPANSION = re.compile(
    r"0\.0\.0\.0\b|(?:放行|关闭|放宽|打开).{0,6}(?:防火墙|入站端口)|"
    r"(?:局域网|私有网|公网|内网|同一\s*Wi.?Fi|家庭网络|公共网络)\s*(?:内|中|下|上|里的)?"
    r"\s*(?:访问|共享|地址|服务器|部署|互通|可用|服务)|"
    r"(?:局域网|公网|内网|同一\s*Wi.?Fi).{0,16}(?:可以访问|能访问|打开地址|通过.{0,8}地址)|"
    r"(?:通过|输入|打开|访问).{0,9}(?:电脑|主机|服务器)?\s*IP(?:\s*地址)?|"
    r"(?:共用|共享|同步|同一个|同一份).{0,8}(?:数据|数据库|记录|存储|账本)|"
    r"(?:同一|单个).{0,6}(?:局域网|共享).{0,7}(?:地址|服务|实例)|"
    r"(?:listen|bind)\s+(?:on|to)\s+(?:all interfaces|0\.0\.0\.0)|"
    r"(?:open|disable|allow through).{0,20}firewall|"
    r"(?:share|sync|shared).{0,20}(?:database|storage|records|across devices)|"
    r"\b(?:lan|public|remote)[ -](?:access|server|deployment)\b", re.I)
PERSISTENCE = re.compile(r"刷新|重载|重新打开|reload|refresh|persist", re.I)


def unconfirmed_device_access(original, instruction=""):
    combined = original + "\n" + instruction
    if not (PHONE.search(combined) and COMPUTER.search(combined) and APP.search(combined)):
        return False
    # Do not treat a prohibition or a question as approval for a new access path.
    clauses = re.split(r"[。！？!?\n；;，,：:（）()]", combined)
    return not any(DEVICE_SHARED.search(clause) and not UNDECIDED.search(clause)
                   for clause in clauses)


def guard_device_prompt(prompt, original, instruction=""):
    if not unconfirmed_device_access(original, instruction):
        return prompt, False
    boundary = ("先验证手机和电脑各自的界面可用性；跨设备访问或共享数据需要另行确认。"
                "在确认前维持现有访问边界，不增加远程访问、网络暴露或放宽认证。")
    # Contradictory instructions cannot be repaired by appending a disclaimer.
    # Keep the original task instead of transmitting the conflicting draft.
    conflicting = any(NETWORK_EXPANSION.search(clause) and not UNDECIDED.search(clause)
                      for clause in re.split(r"[。！？!?\n；;，,：:（）()]", prompt))
    if conflicting:
        prompt = "以用户需求为准，保持已有的范围和限制：\n" + original
        if instruction:
            prompt += "\n本轮调整：" + instruction
        if PERSISTENCE.search(original + "\n" + instruction):
            prompt += "\n分别检查各设备在同一浏览器刷新后能读取原有记录。"
    return prompt + "\n\n" + boundary, conflicting
