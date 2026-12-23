---
name: permissions-and-transparent
description: 用户说"别每次都问""把截图改成不用问""打开 / 关闭通透模式""禁止它点鼠标"，或问"现在的权限设置是什么""通透模式是什么"时用。
---

# 权限表和通透模式

| 权限项 | 键 | 备注 |
|---|---|---|
| 看屏幕 | screenshot | |
| 点击 / 输入文字 / 按快捷键 / 滚动 | click / type / hotkey / scroll | |
| 打开程序 | open_app | |
| 切换模型 / 换厂商 | switch_model / switch_provider | |
| 一次批准一串步骤 | batch | 默认 allow；改成 ask 会退回每步都问 |
| 后台运行命令 | background_job | |
| 账号里的其他连接器 | other_connectors | 默认 deny；改了要重连引擎 |
| 发消息给别的会话 | send_to_session | 通透模式下也问；要不问，只能把这一项改成 allow |

每项取值 ask（每次问）/ allow（不用问）/ deny（禁止，不问）。`get_permissions` 看现状，`set_permission` 改一项，改权限本身会口头确认。

| 用户说 | 你敲 |
|---|---|
| "截图别问了 / 点击不用问" | `set_permission` screenshot / click, allow |
| "禁止它打开程序" | `set_permission` open_app, deny |
| "打开通透模式 / 别每次都问" | `set_transparent` true |
| "关掉通透模式" | `set_transparent` false |
| "现在的权限是什么" | `get_permissions` |

## 摊牌

用户嫌烦时两条路：

- **逐项放开**：哪项烦改哪项为 allow。
- **通透模式**：所有 ask 的动作直接做，只剩删除和覆盖已有文件会问；deny 的仍禁止。程序按动作本身判断，不是你判断。开要确认一次，关立即生效。

## 选择

问一句：放开某几项，还是开通透模式。用户直接说了就照做。

## 走完

- 改一项：【你】`set_permission`，name 用上表的键，value 用 ask / allow / deny。
- 通透模式：【你】`set_transparent`，on 为 true 开、false 关。
- 问现状：【你】`get_permissions`，照念。

## 停下让用户做的

没有，确认是程序口头问的。

## 验证

`get_permissions` 回读那一项念给用户。

## 坑

| 现象 | 做法 |
|---|---|
| 通透模式开着 | 用户听不到申请，你要把在做什么说清 |
| 用户说"怎么又变烦了" | 先看 batch 是不是被改成 ask |
| 桌面动作全被拒、权限明明是 allow | 用户在别的项目线或后台模式，和权限无关，等他回来 |
| 改 other_connectors | 要重连 Claude，对话保留，先说一声 |
