"""开发中功能清单和显式启用开关。"""
import os

# id 是 CMCC_ENABLE_WIP 使用的稳定标识；platforms 也是 run_all 的平台名。
WIP_FEATURES = {
    "coclucky": {"name": "幸运三日签", "scripts": ["cmcc_coc.py --lucky3"], "platforms": ["coclucky"]},
    "cut": {"name": "福建砍价", "scripts": ["cmcc_cut.py"], "platforms": ["cut"]},
    "fjclock": {"name": "天天打卡", "scripts": ["cmcc_fj_clock.py"], "platforms": ["fjclock"]},
    "coc": {"name": "周三充值日 7 日打卡", "scripts": ["cmcc_coc.py"], "platforms": ["coc"]},
    "qqt": {"name": "全球通", "scripts": ["cmcc_qqt.py"], "platforms": ["qqt"]},
    "satisfaction": {"name": "满意度", "scripts": ["cmcc_satisfaction.py"], "platforms": []},
}

def is_wip(feature_id):
    """判断功能是否在开发中，与开发者是否启用无关。"""
    return feature_id in WIP_FEATURES

def is_enabled(feature_id):
    enabled = {item.strip() for item in os.environ.get("CMCC_ENABLE_WIP", "").split(",")}
    return "*" in enabled or feature_id in enabled

def blocked(feature_id):
    if not is_wip(feature_id) or is_enabled(feature_id):
        return False
    print(f"[{WIP_FEATURES[feature_id]['name']}] 开发中，已跳过；开发者可通过 CMCC_ENABLE_WIP={feature_id} 显式开启。")
    return True
