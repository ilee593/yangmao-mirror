# telecom_common

电信脚本共享库，不是独立任务入口。

- `auth.py`：统一认证登录、Ticket、`jt-sign` SSO、通用加密
- `tianyi/daily.py`：营业厅签到/金豆/宠物/转盘
- `telecom_rights/daily.py`：等级会员权益查询/兑换

青龙订阅时把 `telecom_common` 填到 **依赖文件**，不要放白名单。依赖文件会随项目
复制到脚本目录，但不会单独建定时任务。不要手动给本目录建任务。

