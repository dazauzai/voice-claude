---
name: permissions-and-transparent
description: 用户说"别每次都问""以后还是问我""把截图改成不用问""打开 / 关闭通透模式""打开 / 调到 / 关掉 Bypass 模式""禁止它点鼠标"，或问"现在的权限设置是什么""通透模式是什么"，或你要问用户一个问题、让他选时用。
---

# 权限表、都允许、通透模式，和问用户

| 权限项 | 键 | 备注 |
|---|---|---|
| 修改已有文件 | native_write | DeepSeek / Kimi / GPT 的线；新建文件不问，自我修改的副本里不问。移动、改名文件（`move_files`）也归这一项，哪条线都算。删文件（`delete_files`）设成 allow、开着通透模式也每次都问 |
| 运行高危系统命令 | native_shell | 同上；删除、覆盖、结束程序、改系统、安装、往外发东西的命令，普通命令不问 |
| 后台运行命令 | background_job | |
| 看屏幕 | screenshot | |
| 点击 / 输入文字 / 按快捷键 / 滚动 | click / type / hotkey / scroll | |
| 打开程序 | open_app | |
| ok-use 运行系统命令 / 结束进程 | ok_use_command / ok_use_kill | |
| ok-use 删除或覆盖文件 / 占用鼠标键盘 | ok_use_delete / ok_use_foreground | |
| Codex 在沙箱外运行命令 / 改工作区外的文件 | codex_shell / codex_edit | |
| 切换模型 / 切换服务商 | switch_model / switch_provider | |
| 一次批准一串步骤 | batch | 默认 allow；改成 ask 会退回每步都问 |
| 账号里的其他连接器 | other_connectors | 默认 deny；改了要重连引擎 |
| 发消息给别的 Claude 会话 | send_to_session | 通透模式下也问；要不问，只能把这一项改成 allow |
| 自我修改并重启 / 更新 voice-claude | self_dev_apply / update | 通透模式下也问 |

每项取值 ask（每次问）/ allow（不用问）/ deny（禁止，不问）。`get_permissions` 看现状，`set_permission` 改一项，改权限本身会口头确认。

| 用户说 | 你敲 |
|---|---|
| "改文件别问了" | `set_permission` native_write, allow |
| "截图别问了 / 点击不用问" | `set_permission` screenshot / click, allow |
| "禁止它打开程序" | `set_permission` open_app, deny |
| "打开通透模式 / 别每次都问" | `set_transparent` true |
| "关掉通透模式" | `set_transparent` false |
| "打开 / 调到 Bypass 模式" | `set_bypass` true |
| "关掉 Bypass 模式" | `set_bypass` false |
| "以后还是问我 / 别自动允许了" | `forget_allowed` |
| "现在的权限是什么" | `get_permissions` |

## 摊牌

用户嫌烦时三条路：

- **都允许**：有的申请卡片上有这个按钮（或说"可以，以后都不用问"），只管这个对话、只管这一类：一个文件夹里改文件、同一条命令、一种桌面操作。你替他按不了。删除、往外发东西没有这个按钮。
- **逐项放开**：哪项烦改哪项为 allow。native_write 改成 allow 以后，只有删文件、往「启动」文件夹里放、移到别的电脑上还问。
- **通透模式**：所有 ask 的动作直接做，只剩删除、修改或覆盖已有文件会问（移动、改名不盖掉别的文件，能全部放回，不问；放进「启动」文件夹、移到别的电脑上的照样问）；deny 的仍禁止。程序按动作本身判断，不是你判断。开要确认一次，关立即生效。
- **Bypass 模式（当前对话）**：仅对当前前台对话生效，切换对话或重启后自动关闭。普通桌面操作、命令、读取和编辑已有文件免确认直接做；后台桌面、删除和设为禁止的操作仍受限制。调用 `set_bypass` 开启时程序会先向用户确认，关闭立即生效。

## 选择

问一句：放开某几项，还是开通透模式。用户直接说了就照做。

## 问用户

`ask_user`：答案会改变你接下来做什么、你自己又定不了时用。2 到 4 个选项，推荐的放第一个，写成"名字：一句说明"；不给选项就是请他说一句。它一直等到用户回答。

- 要用户同意才能做的步骤不用它：直接做，程序会问。
- 一次问一件事。能自己定的自己定，做完说一句怎么定的。
- 回答是"用户没有回答"：按你推荐的做，说明这是你定的；不可逆的先放着。

## 走完

- 改一项：【你】`set_permission`，name 用上表的键，value 用 ask / allow / deny。
- 通透模式：【你】`set_transparent`，on 为 true 开、false 关。
- Bypass 模式：【你】`set_bypass`，on 为 true 开、false 关（开启由程序向用户确认，关闭立即生效）。
- 问现状：【你】`get_permissions`，照念。

## 停下让用户做的

没有，确认是程序口头问的。

## 验证

`get_permissions` 回读那一项念给用户。

## 坑

| 现象 | 做法 |
|---|---|
| 通透模式开着 | 用户听不到申请，你要把在做什么说清 |
| 通透模式开着，改文件还在问 | 改动已有文件算覆盖；要不问，把 native_write 改成 allow |
| 什么都被拦下，说"先出方案" | 和权限表无关，通透模式、都允许都不管用；见 plan-and-progress |
| 用户说"怎么又变烦了" | 先看 batch 是不是被改成 ask |
| 桌面动作全被拒、权限明明是 allow | 用户在别的项目线或后台模式，和权限无关，等他回来 |
| 改 other_connectors | 要重连 Claude，对话保留，先说一声 |
