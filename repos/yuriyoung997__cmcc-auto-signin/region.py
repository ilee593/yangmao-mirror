"""号码归属地区（省份 / 地市）：识别、展示与地市活动的门槛判断。

地区编码沿用中国移动 App 自己的写法（抓包里的 provinceCode / cityCode、
refreshSession 的 prov / city、领券中心的 loginProvince / loginCity）：
  · 省份是 3 位，取省会长途区号去掉开头的 0，如 591 = 福建、731 = 湖南、100 = 北京；
  · 地市是带 0 的长途区号，如 0596 = 漳州。

来源优先级（谁都没有就是「未识别」，**不再猜一个省**）：
  1. 抓包里 App 自己发出的 appTokenLogin / refreshSession 请求（har_import 导入时写进配置）；
  2. 登录响应里如果带了地区字段（from_login_data，尽力而为，见下）；
  3. 账号配置里已有的 province_code / city_code。

以前三处各写了一套默认值（全国签到 731/0731 湖南、HAR 导入 591/0596 漳州、
领券中心 591/0596），没识别出来的号会被悄悄当成别的省。现在没识别就留空并在日志里说明。
"""
from __future__ import annotations

import base64
import json
import re
from typing import Any, Mapping

# 中国移动省份编码（省会长途区号去 0；直辖市取 3 位区号）
PROVINCES = {
    "100": "北京", "220": "天津", "210": "上海", "230": "重庆",
    "311": "河北", "351": "山西", "471": "内蒙古",
    "240": "辽宁", "431": "吉林", "451": "黑龙江",
    "250": "江苏", "571": "浙江", "551": "安徽", "591": "福建", "791": "江西", "531": "山东",
    "371": "河南", "270": "湖北", "731": "湖南", "200": "广东", "771": "广西", "898": "海南",
    "280": "四川", "851": "贵州", "871": "云南", "891": "西藏",
    "290": "陕西", "931": "甘肃", "971": "青海", "951": "宁夏", "991": "新疆",
}

# 地市名先只收福建九市（项目里的地市专属活动目前都在福建）；
# 其它省的地市照样能识别、能做门槛判断，只是界面上显示区号。
CITIES = {
    "591": {
        "0591": "福州", "0592": "厦门", "0593": "宁德", "0594": "莆田", "0595": "泉州",
        "0596": "漳州", "0597": "龙岩", "0598": "三明", "0599": "南平",
    },
}

PROV_RE = re.compile(r"^\d{3}$")
CITY_RE = re.compile(r"^0\d{2,3}$")

# 登录响应 / jwt 载荷里可能出现的地区字段名（按优先级）
_PROV_KEYS = ("provinceCode", "province_code", "prov", "loginProvince", "provCode")
_CITY_KEYS = ("cityCode", "city_code", "city", "loginCity")


def normalize(prov: Any, city: Any) -> tuple[str, str]:
    """清洗一对编码；格式不对的一律当没有（不猜）。

    地市脱离省份没有意义（不同省可能撞区号前缀写法），所以省份无效时地市也丢掉。
    """
    p = str(prov or "").strip()
    c = str(city or "").strip()
    if not PROV_RE.fullmatch(p):
        return "", ""
    if not CITY_RE.fullmatch(c):
        c = ""
    return p, c


def of_config(cfg: Any) -> tuple[str, str]:
    """从账号配置（dict 或 cmcc_sign.Config）读出地区，未识别返回空串。"""
    if isinstance(cfg, Mapping):
        return normalize(cfg.get("province_code"), cfg.get("city_code"))
    return normalize(getattr(cfg, "province_code", ""), getattr(cfg, "city_code", ""))


def province_name(prov: str) -> str:
    return PROVINCES.get(str(prov or ""), "")


def city_name(prov: str, city: str) -> str:
    return CITIES.get(str(prov or ""), {}).get(str(city or ""), "")


def label(prov: Any, city: Any) -> str:
    """界面/日志用的中文名：「福建·漳州」，认不出名字的显示编码，没有就是「未识别」。"""
    p, c = normalize(prov, city)
    if not p:
        return "未识别"
    pn = province_name(p) or f"省份 {p}"
    if not c:
        return pn
    return f"{pn}·{city_name(p, c) or c}"


def _pick(obj: Mapping[str, Any]) -> tuple[str, str]:
    prov = next((obj.get(k) for k in _PROV_KEYS if obj.get(k) not in (None, "")), "")
    city = next((obj.get(k) for k in _CITY_KEYS if obj.get(k) not in (None, "")), "")
    return normalize(prov, city)


def _jwt_payload(token: Any) -> dict:
    """只解码 jwt 的载荷段（不校验签名，只用来读地区字段）。"""
    parts = str(token or "").split(".")
    if len(parts) != 3:
        return {}
    seg = parts[1]
    try:
        raw = base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4))
        obj = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError):
        return {}
    return obj if isinstance(obj, dict) else {}


def from_login_data(data: Any) -> tuple[str, str]:
    """尽力从 appTokenLogin 响应的 data 里读地区：先看 data 本身，再看 data.jwt 的载荷。

    仓库里还没有带响应体的登录抓包，不确定服务端会不会下发这些字段；
    读不到就返回空串，调用方照旧用配置里的值。
    """
    if not isinstance(data, Mapping):
        return "", ""
    found = _pick(data)
    if found[0]:
        return found
    payload = _jwt_payload(data.get("jwt"))
    for obj in (payload, payload.get("data") if isinstance(payload.get("data"), Mapping) else {}):
        found = _pick(obj)
        if found[0]:
            return found
    return "", ""


# ---------------------------------------------------------------- 活动适用地区登记表
#
# 每个活动登记它面向哪里：provinces / cities 都为空 = 全国。
# 这里是内置默认值；发布后要改地区、开关（enabled）、起止日期（starts / ends），
# 发一个签名的策略包就行（strategy.py），不用重新打 exe。
# 以后接新的地市活动，只要在这里加一行（再写活动脚本本身），
# run_all 按账号地区自动挑：地区对得上才跑，对不上就跳过并说明原因。
# 账号地区还没识别时一律照跑（交给服务端判），不能因为没识别就把本地号拦掉。
FUJIAN = frozenset({"591"})

ACTIVITIES = {
    # 全国活动
    "qwhd": {"name": "全国签到"},
    "doumi": {"name": "AI豆苗养成记"},
    "qqt": {"name": "全球通签到"},
    "coc": {"name": "周三充值日 7 日打卡"},
    "coclucky": {"name": "幸运三日签"},
    "voucher": {"name": "领券中心"},
    "wed": {"name": "周三充值日"},
    "seckill": {"name": "秒杀"},
    "satisfaction": {"name": "满意度"},
    "lingxi": {"name": "灵犀福利官"},
    "bill26": {"name": "2026年度通信人设"},
    # 福建移动（BASS：wap.fj.10086.cn / app.fmcc.com.cn）
    "bass": {"name": "福建活动", "provinces": FUJIAN},
    "cut": {"name": "福建砍价", "provinces": FUJIAN},
    "fjclock": {"name": "福建天天打卡", "provinces": FUJIAN},
    "luck": {"name": "优惠专区抽奖", "provinces": FUJIAN},
    "xxl": {"name": "一起消消乐", "provinces": FUJIAN},
    "xunbao": {"name": "环闽寻宝记", "provinces": FUJIAN},
    # 地市专属（ends：活动最后一天，过了 run_all 就不再跑这个平台）
    "zhangzhou": {"name": "山海漳州翻卡", "cities": frozenset({"0596"}), "ends": "2026-12-31"},
}


def activity(activity_id: str) -> dict:
    """生效的登记：内置登记表 + 策略包的覆盖（没配公钥 / 没有包时就是内置的）。

    没登记的活动返回空字典（当全国活动、一直开着处理），保证老功能照旧运行。
    """
    base = ACTIVITIES.get(activity_id)
    if base is None:
        return {}
    try:
        import strategy
        return strategy.activity(activity_id, base)
    except Exception:       # noqa: BLE001  策略包出任何问题都不能拖垮签到，退回内置
        return dict(base)


def _today(today: Any = None):
    if today is not None:
        return today
    import strategy
    return strategy.today_cn()


def disabled(activity_id: str) -> bool:
    """策略包把这个活动停用了（enabled=false）。"""
    return activity(activity_id).get("enabled") is False


def offline(activity_id: str, today: Any = None) -> str:
    """活动今天开不开：开着返回空串，否则返回原因（策略包停用 / 还没开始 / 已结束）。

    日期按北京时间，starts / ends 当天都算开着。只能「关」：开发中的功能
    （features.py）是否放行仍由 CMCC_ENABLE_WIP 决定，包里 enabled=true 不会打开它。
    """
    act = activity(activity_id)
    if disabled(activity_id):
        return "活动已停用（策略包）"
    day = _today(today)
    if act.get("starts") and day.isoformat() < act["starts"]:
        return f"活动 {act['starts']} 才开始"
    if ended(activity_id, day):
        return f"活动已结束（{act.get('ends')}）"
    return ""


def scope_label(activity_id: str) -> str:
    """活动面向的地区，如「全国」「福建」「福建·漳州」。"""
    act = activity(activity_id)
    cities = sorted(act.get("cities") or ())
    if cities:
        return "、".join(label(_province_of_city(c), c) if _province_of_city(c) else c for c in cities)
    provs = sorted(act.get("provinces") or ())
    if provs:
        return "、".join(province_name(p) or p for p in provs)
    return "全国"


def applies(activity_id: str, prov: str, city: str) -> bool | None:
    """这个地区能不能参加：True / False；地区没识别到需要的那一级就返回 None（未知）。

    没登记的活动当全国活动处理，保证老功能照旧运行。
    """
    act = activity(activity_id)
    cities = act.get("cities") or ()
    provs = act.get("provinces") or ()
    if cities:
        if city:
            return city in cities and (not prov or _province_of_city(city) in ("", prov))
        if prov and not any(_province_of_city(c) == prov for c in cities):
            return False       # 省份都不对，不用等地市
        return None
    if provs:
        return (prov in provs) if prov else None
    return True


def gate(activity_id: str, cfg: Any) -> tuple[bool, str]:
    """按账号地区决定跑不跑：(要不要跑, 说明)。

    · 对得上 → 跑，说明是账号地区；
    · 对不上 → 不跑（服务端也不会给机会，白白换一次票）；
    · 没识别 → 照跑，并提示导入抓包识别。
    · 策略包把活动停用了 → 谁都不跑。开放日期由 run_all 在平台一级判断（offline），
      手动单独跑脚本不拦日期。
    """
    if disabled(activity_id):
        return False, f"{activity(activity_id).get('name') or activity_id}已停用（策略包），跳过"
    p, c = of_config(cfg)
    ok = applies(activity_id, p, c)
    want = scope_label(activity_id)
    if ok is None:
        return True, f"未识别该号的地区，照常尝试（活动限{want}）；导入一次抓包即可识别"
    if ok:
        return True, label(p, c)
    return False, f"该号属于{label(p, c)}，活动限{want}，跳过"


def auto_gate(activity_id: str, cfg: Any) -> tuple[bool, str]:
    """自动运行（run_all）用的门槛：和 gate 一样，只是**地市活动不给没识别的号盲试**。

    全国 / 全省活动没识别照跑（绝大多数号都能参加）；地市活动面向的号很少，
    没识别的号挨个去换票只会白白请求，所以等抓包识别出地区后再自动加入。
    手动单独跑脚本仍按 gate 照常尝试。
    """
    ok, why = gate(activity_id, cfg)
    act = activity(activity_id)
    if ok and act.get("cities") and applies(activity_id, *of_config(cfg)) is None:
        return False, (f"未识别该号的地区，地市活动（限{scope_label(activity_id)}）自动运行时不盲试；"
                       "导入一次该号的抓包识别出地区后自动加入")
    return ok, why


def ended(activity_id: str, today: Any = None) -> bool:
    """活动登记了结束日期（ends，含当天，北京时间）且已经过了。没登记结束日期的永远 False。

    结束日期可被策略包改（延期 / 提前结束）。
    """
    end = str(activity(activity_id).get("ends") or "")
    if not end:
        return False
    return _today(today).isoformat() > end


def regional_for(prov: str, city: str) -> list[str]:
    """该地区能参加的**非全国**活动 id（控制台展示用，也是以后自动匹配的入口）。"""
    out = []
    for aid in ACTIVITIES:
        act = activity(aid)
        if (act.get("provinces") or act.get("cities")) and not disabled(aid) and applies(aid, prov, city):
            out.append(aid)
    return out


def _province_of_city(city: str) -> str:
    return next((p for p, cities in CITIES.items() if city in cities), "")
