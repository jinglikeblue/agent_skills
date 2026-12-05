# QQMailChat

[QQMailChat UML 活动图](./Designs/QQMailChat-流程图.html) 展示设备名设置、邮件分流、会话排队、自动回信和本机完成通知。下载 HTML 后可离线打开。

通过 QQ 邮箱接收本地 Codex 的完成通知、发邮件新建或继续会话，以及直接回复通知继续原会话。

## 安装

需要 Windows、Python 3.13 或更新版本，以及已登录的本地 Codex。收信功能还需要 PATH 上的 `codex` CLI，其 App Server 须支持项目相关接口。发信和收信分别使用 QQ 邮箱的 SMTP 和 IMAP 服务。在 QQ 邮箱网页版开启需要的服务，并生成客户端授权码。

在 PowerShell 中运行以下命令。如果已经克隆仓库，从仓库根目录进入 `codex\QQMailChat` 后执行安装命令即可。

```powershell
git clone https://github.com/jinglikeblue/agent_skills.git
Set-Location .\agent_skills\codex\QQMailChat
python -I -X utf8 .\install.py
```

安装器将脚本复制到 Codex 配置目录下的 `qq-mail`，安装 `qq-mail-notify` Skill，并将两条 Hook 合并到用户级 `hooks.json`。初次修改已有 Hook 文件时，原文件会备份为 `hooks.json.qqmailchat.bak`。重新运行安装器可更新脚本，已有邮箱设置、订阅、其他 Hook 和收信记录会保留。

更新前若收信监听正在运行，等在途任务和回执处理完成后先停止监听，安装更新后再启动。

在 Codex **设置 → Hooks** 中审查并信任指向 `codex_qq_mail.py` 的 `UserPromptSubmit` 和 `Stop`。在 Codex CLI 中也可以通过 `/hooks` 操作。新增或变更的 Hook 需要重新审查。 [Codex Hooks 文档](https://learn.chatgpt.com/docs/hooks#review-and-trust-hooks)

## 配置邮箱

```powershell
# 自定义了 CODEX_HOME 时，使用对应的本机配置目录。
$codexProfile = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $env:USERPROFILE '.codex' }
$mailHome = Join-Path $codexProfile 'qq-mail'
$mail = Join-Path $mailHome 'codex_qq_mail.py'
$inbox = Join-Path $mailHome 'codex_qq_inbox.py'

powershell.exe -NoProfile -STA -ExecutionPolicy RemoteSigned -File (Join-Path $mailHome 'qq-mail-credential-window.ps1') -Protocol both
```

在弹窗中输入自己的 QQ 邮箱地址和客户端授权码。`smtp: verified` 和 `imap: verified` 表示相关服务已验证并保存。仅需完成通知时，使用 `-Protocol smtp`。授权码由 Windows DPAPI 加密，绑定当前 Windows 用户。使用相同 Windows 用户运行安装后的脚本。将本机 `qq-mail` 目录当作私有数据保存，其中还包含邮箱地址、订阅和收信记录。

也可以在本机终端使用 `python -I -X utf8 $mail setup` 或 `python -I -X utf8 $inbox setup`，按提示隐藏输入授权码。收信 `setup` 可配置允许发指令的地址和新项目根目录。同一个 QQ 邮箱已经配置发信时，可以回车复用其授权码。

## 在每台电脑上设置设备名

多台电脑可共用一个 QQ 邮箱。要用邮件主题选中其中一台，请在每台电脑上设置不同的设备名。设备名可用 1 至 32 个汉字、英文字母、半角数字或连字符，首尾须为汉字、英文字母或半角数字。英文字母忽略大小写。`AIChat`、`AI会话` 和 `完成通知` 为保留名称。

通过终端运行收信 `setup` 时，可在「本机设备名」提示中填写名称。已有名称时直接回车会保留它。通过弹窗配置好邮箱后，或想给现有安装增设、修改设备名时，先停止监听，再在[配置邮箱](#配置邮箱)所用的 PowerShell 窗口中运行以下命令。

```powershell
python -I -X utf8 $inbox route --device-name office-pc
python -I -X utf8 $inbox check
```

在另一台电脑上把 `office-pc` 换成不同的名字，例如 `home-pc`。设备名保存在本机 `qq-mail/inbox-settings.json` 的 `device_name` 字段中。`check` 和监听启动时会显示设备名及配置路径。设置或更名后，重新运行 `run` 启动监听。未设置设备名的监听器仍可处理无设备名前缀的指令。

## 接收完成通知

先运行 `python -I -X utf8 $mail test`，确认能收到测试邮件。测试邮件默认发至已配置的 QQ 邮箱。

完成通知、自动回信和失败回执均提供适合手机阅读的 HTML 正文和纯文本备用版本。常用 Markdown 标题、列表、表格、引用、代码块和链接会在 HTML 中排版显示。

### 每轮结束自动发邮件

给目标会话开启**长期邮件通知**，只需设置一次。之后这条会话每轮结束时都会自动向订阅地址发送通知，直到关闭订阅。使用前请配置 SMTP，并在 Codex 中信任 `Stop` Hook。

直接在目标 Codex 会话里说下面这句话，将示例地址换成你的收件邮箱。

> 给当前会话开启长期邮件通知。以后这条会话每轮结束时，都发邮件给 `name@example.com`，直到我关闭。

也可以复制目标会话的 `codex://threads/…` 链接或完整会话 ID，在[配置邮箱](#配置邮箱)所用的 PowerShell 窗口中运行：

```powershell
$chat = Get-Clipboard -Raw
python -I -X utf8 $mail enable $chat 'name@example.com'
```

再次执行 `enable` 可以更换这条会话的订阅地址。若某轮临时指定了收件人，那一轮优先使用临时地址。

运行 `python -I -X utf8 $mail list` 可以查看已订阅的会话。要关闭订阅，先确认 `$chat` 是目标会话的链接或 ID，再运行 `python -I -X utf8 $mail disable $chat`。

### 用标题标记开启每轮通知

1. 已安装旧版时，拉取仓库更新，从仓库根目录运行 `python -I -X utf8 .\codex\QQMailChat\install.py`。
2. 确认已配置 SMTP，并在 Codex 中信任 `UserPromptSubmit` 和 `Stop` Hook。
3. 在目标会话标题中添加半角标记 `[通知name@example.com]`，例如 `构建排查 [通知name@example.com]`，即可把每轮完成通知发到该邮箱。只写 `[通知]` 时，使用本机保存的默认邮箱。移除标记即可关闭标题通知。

每轮按 **本轮已登记的地址 → 会话长期订阅地址 → 标题指定的地址 → `[通知]` 对应的默认邮箱** 选择收件人。临时登记的地址只用一轮。标题直接指定邮箱时，可省略默认邮箱设置。

当 `[通知]` 需要默认邮箱而本机尚未保存时，在该会话提交下一条任务消息，`UserPromptSubmit` 就会打开 Windows 输入框。保存的邮箱可用于本轮及以后需要默认邮箱的通知。取消或关闭窗口后，下一条需要默认邮箱的任务仍可弹窗。仅修改标题时，要等到提交任务才会触发输入框。

`Stop` Hook 按会话 ID 读取任务结束时的原始标题，在格式化邮件主题前检查通知标记。标题包含多个不同的有效邮箱标记，或 `[通知]` 仍缺少默认邮箱时，跳过标题通知。各通知来源共用同一轮次的去重记录。如果该轮的原邮件回信也会发往选中的地址，两者合并为一封。 [活动图中的收件人选择](./Designs/QQMailChat-流程图.html#stop-hook)

### 只通知当前一轮

在本机 Codex 任务末尾另起一行，写 `完成后邮件通知`。首次省略地址时会打开 Windows 输入框，填入地址后点「保存」。本轮和之后省略地址的通知都使用该邮箱。取消、关闭窗口或等待超时后可在下次重新输入。

要更换默认邮箱，在本机 Codex 单独发送 `修改默认接收通知邮件地址`。窗口会预填当前地址，保存后以后省略地址的通知会使用新地址。取消或关闭窗口会保留原地址。

只想为本轮指定收件人时，在通知指令后加上地址。

```text
结束后邮件通知 name@example.com
```

本轮结束时发送一次。新完成通知的主题为 `[完成通知][工作目录名][会话名][会话ID]`，最后一段为完整会话 ID。已设置设备名时，主题会带 `[office-pc]` 这样的设备名前缀。正文包含本轮问题及最终答复。工作目录名优先用 Codex 侧栏中与该目录唯一匹配的显示名，其次用实际文件夹名。手工调用发信脚本时，用 `send_notice(..., thread_id=实际会话ID)` 登记邮件与会话的对应关系。

## 用邮件发起任务或续聊

```powershell
python -I -X utf8 $inbox check
if ($LASTEXITCODE -eq 0) {
    python -I -X utf8 -u $inbox run
}
```

首次运行时，等终端显示「已记录收件起点」再发指令。监听每 30 秒检查一次收件箱，保持终端打开，按 `Ctrl+C` 停止。主动发送指令邮件时，默认只允许用已配置的 QQ 邮箱发给自己，邮件客户端需要保留一份已发送副本。若需允许其他邮箱主动发指令，先停止监听，再用收信 `setup` 更新允许的地址。外部地址仍须通过 QQ 邮箱提供的身份校验。

### 跟随 Codex 桌面端自动收信

Windows 上可选择让监听跟随 Codex 桌面端。在[配置邮箱](#配置邮箱)所用的 PowerShell 窗口中运行以下命令。任务以当前 Windows 用户身份运行，约一分钟内发现打开的 Codex 桌面端后启动收信。退出桌面端后，监听会让正在处理的任务结束，再退出。

```powershell
# 让 Windows 计划任务按桌面端的运行状态启停监听。
$followCodex = Join-Path $mailHome 'qq-mail-follow-codex.ps1'
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File $followCodex -Action Enable
```

用 `-Action Status` 查询跟随状态，用 `-Action Disable` 关闭。跟随模式的日志位于本机 `qq-mail/inbox-follow-codex.log`。它与手动 `run` 共用同一把锁和收件游标。该模式识别 Windows 上的 OpenAI 桌面应用进程，桌面最小化时仍会收信。

通过允许的地址，向已配置的 QQ 邮箱发送新邮件，保留主题中的方括号。

```text
主题  [AI会话][工具目录][构建排查]
正文  请检查最新的 Windows 构建日志，找出第一处失败。
```

主题前缀也可写成 `[AIChat]`，字母大小写均可。只有一段且它不是完整会话 ID 时，按 `Global` 下的会话名解析。例如 `[AI会话][构建排查]`、`[AiChat][构建排查]` 和 `[aichat][Global][构建排查]` 等价。单段是完整会话 ID 时，直接按 ID 查找。

### 用主题选择设备

在 `[AICHAT]` 或 `[AI会话]` 前加一段 `[设备名]`。以下示例发给同一个 QQ 邮箱，只有设置为 `office-pc` 的监听器会尝试执行。

```text
主题  [office-pc][AICHAT][工具目录][构建排查]
正文  请检查最新的 Windows 构建日志，找出第一处失败。
```

省略设备名时，各台监听器会独立校验和处理。例如两台电脑都在监听，发 `[AICHAT][构建排查]` 可能各执行一轮。若两台设备重名，带该设备名的邮件也可能在两台执行。没有匹配设备时，各台监听器跳过邮件并更新各自的收件进度，邮箱里不会收到失败回执。

### 按名称或 ID 选择会话

指令主题使用 `[AI会话][工作目录名][会话名]`。收信时先按会话的实际工作目录查找，工作目录名可用侧栏显示名或实际文件夹名，字母大小写均可。会话名按显示名匹配。如果没有工作目录匹配的会话，程序可按旧主题的项目名查找。找不到已有会话时可创建新会话，新项目默认放在 Windows 用户目录的 `CodexMailProjects` 下。匹配到多个同名目标时，程序会回信提示使用会话 ID。

若已知本地会话 ID，可以用 `[AI会话][会话ID]` 直接继续已有会话，包括未归入项目的会话。从 Codex 会话链接复制 `threads/` 后的完整 ID，填到主题中。发件地址须在允许列表中。两种主题格式的邮件在目标会话被占用时都会排队。

```text
主题  [AI会话][01234567-89ab-4def-8123-456789abcdef]
正文  请继续上一次的任务。
```

发件人通过校验后，如果主题缺少有效的会话名、找不到指定 ID，或按名称提交时遇到同名目标、工作目录不可用等问题，监听程序会在原邮件线程里回信说明原因。失败回执需要已配置的 SMTP 发信服务。

主动指令邮件的外部发件地址默认通过 QQ 邮箱的 DMARC 校验。本机 `inbox-settings.json` 可以通过 `spf_senders` 为单个允许地址显式启用 SPF 验证。该地址仍须列在 `senders` 中，且与 QQ 邮箱校验通过的信封发件地址完全一致。

可以从原收件邮箱直接回复完成通知或完成后的回信。保留邮件客户端生成的主题和回复头，程序优先查找本机登记的原邮件关联。回复头无法关联时，新版完成通知可用主题中的会话 ID 定位。若本机保存了该收件人的发送记录，回复按原收件人的规则校验。若只有主题中的会话 ID，发件人须在主动指令允许列表中，并通过同样的身份校验。旧通知的续聊码仍可用于原线程。程序只把新写的正文提交给 Codex，会话忙时会等前一轮结束。

无论主动发指令邮件，还是回复已有通知，由邮件触发的这一轮完成后，监听程序都会用 SMTP 给通过校验的发件邮箱回信。回信保留原邮件的回复头。已设置设备名时，回信主题如 `Re: [office-pc][AICHAT][构建排查]`。直接回复其中一封回信，可继续它对应的本机会话。设备更名后，可用新设备名和本机会话 ID 另发指令，继续已有的会话。

如果本轮完成通知也选中该发件地址，两者合并为一封原线程回信。你也可以明确指定其他收件地址，或为其他地址保留该会话的长期订阅。

## 排查与停用

- **没有完成通知**。确认已信任两条 Hook，再运行发信 `test`。升级前已安装的版本如无法打开默认邮箱输入框，重新运行安装器，并在 Codex 中审查更新后的 `UserPromptSubmit` Hook。
- **没有执行指令邮件**。确认 `check` 通过，监听窗口仍在运行，邮件在 QQ 收件箱中，且发送时间晚于首次监听建立收件起点的时间。主题指定设备时，核对设备名是否和目标电脑显示的一致。用 QQ 发给自己时，确认「已发送」内有副本。终端会显示被拒绝的邮件或 App Server 错误。
- **通过邮件触发的任务完成后没有收到回信**。确认 SMTP 已配置，监听窗口仍在运行。程序会在轮询时检查完成状态。若终端显示「投递结果未知」，请先检查邮件是否已经到达。
- **停用功能**。用 `Ctrl+C` 停止监听，并在 **设置 → Hooks** 中禁用两条 QQMailChat Hook。
