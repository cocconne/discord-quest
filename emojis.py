# emojis.py
# ─────────────────────────────────────────────────────────────────────────────
#  DANH SÁCH EMOJI SỬ DỤNG TRONG BOT
#  Bạn có thể thay đổi các giá trị này để tùy chỉnh giao diện.
#  Mỗi emoji có một tên (key) và giá trị (value) là chuỗi emoji hoặc custom emoji.
#
#  - Đối với custom emoji (animated hoặc static): dùng cú pháp <a:tên:id> hoặc <:tên:id>
#  - Đối với unicode: copy trực tiếp ký tự emoji
# ─────────────────────────────────────────────────────────────────────────────

# ── 1. CUSTOM ANIMATED EMOJI (dùng trong server) ───────────────────────────
ANIMATED = {
    "greentick": "<a:8H_greentick:1497304173321126120>",
    "errorX": "<a:8H_errorX:1497302619125977129>",
    "loading": "<a:8H_loading:1497302453773799596>",
    "load": "<a:8H_load:1497302500452204586>",
    "kinhngh": "<a:8H_kinhngh:1497302568190218482>",
    "blacktick": "<a:8H_blacktick:1497650836539707553>",
    "baove": "<a:8H_baove:1497302665485619363>",
    "kinhlup": "<a:8H_kinhlup:1499119481824219249>",
    "rewards": "<a:8H_rewards:1497302190136627361>",
    "cupgold": "<a:8H_cupgold:1497302841742590183>",
    "panel_title_left": "<a:quest:1548982151901356053>",
    "panel_title_right": "<a:orbs:1548982358709899314>",
}

# ── 2. UNICODE / CUSTOM EMOJI ──────────────────────────────────────────────
UNICODE = {
    "green_check": "<a:check:1529888950930378958>",
    "red_cross": "<a:error:1529889005024444416>",
    "warning": "<a:warning8h:1529891740704837843>",
    "lock": "<a:lockk:1523384508924166265>",
    "clipboard": "<:clipboard8h:1535375632199061555>",
    "party": "<a:Celebration8h:1535375102521249822>",
    "locked": "<a:lockk:1523384508924166265>",
    "key": "<a:8H_key:1499130300247048212>",
    "phone": "<a:mobile:1529884994489684178>",
    "gamepad": "<a:gamingcontroller:1535379293151174676>",
    "chart": "<:status:1548982264023490711>",
    "stop": "<a:stop:1529891059021254766>",
    "magnifier": "<:kinhlup:1523384441815306290>",
    "info": "<a:Info8h:1535377629421772931>",
    "robot": "<a:dancingnecron:1535380677652906135>",
    "star": "<a:star8h:1529897701615861961>",
    "one": "<:number1:1535387724847259738>",
    "two": "<:number2:1535387964094414988>",
    "three": "<:number2:1535387964094414988>",
    "arrow": "<a:arrowpink:1535384946796134541>",
    "boom": "<a:catbooma:1535386971180892180>",
    "fire": "<a:fire:1535386317943480371>",
    "gear": "<a:settings:1535385641406431323>",
    "mail": "<a:lovenote:1523529077430943764>",
    "clock": "<a:time:1529902479368523926>",
}

EMOJIS = {**ANIMATED, **UNICODE}
