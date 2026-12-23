# 凭据特征提示

以下文件里出现了类似密钥 / 凭据的字符串。上游仓库本身就是公开的，所以这里照原样镜像，仅作提示，方便日后排查。

| 上游仓库 | 文件 | 命中规则 |
|---|---|---|
| `yuriyoung997/cmcc-auto-signin` | `tests/test_sms_login.py` | `hardcoded_cookie` |
| `wsng911/CMCC-sign` | `cmcc_session.py` | `hardcoded_cookie` |
| `lcmovie/YYB-GO-Script-i` | `wx-script/cw.js` | `private_key` |
