# DeepSeek Harness ↔ GitHub 连接说明

> 生成时间：2026-12-05　适用机器：luogang / Windows

## 一、结论

**git 已与 GitHub 打通**，走的是 **SSH over 443** 通道，绕开了本机对 GitHub HTTPS 的封锁。

| 能力 | 状态 | 验证方式 |
|---|---|---|
| SSH 认证 | ✅ | `Hi Robie30! You've successfully authenticated` |
| clone / pull | ✅ | 实际克隆 `octocat/Hello-World` 成功 |
| push | ✅ | 实际向远程推送 `dsh-verify` 分支成功，随后删除 |
| gh 命令行 | ❌ 不可用 | 它只走 HTTPS API，被网络阻断 |

## 二、为什么必须走 SSH

本机对 GitHub 的 HTTPS 访问被网络层拦截，实测数据：

- `github.com` / `api.github.com` 的 443 端口 TLS 握手 **10/10 次全部重置**
- DNS 曾被污染到 `20.247.166.64`（非 GitHub 地址），后恢复为真实 IP，但 TLS 依然被重置
- 判定：**TLS 层按域名拦截**，不是单纯 DNS 问题
- 而 `ssh.github.com:443` 的 SSH 协议是通的 → 因此用 SSH 替代 HTTPS

因为 HTTPS 不通，`winget install Git.Git / GitHub.cli` 也下载失败（安装包托管在 github.com）。
本机 git 用的是 GitHub Desktop 自带的 `git 2.56.1`。

## 三、做了哪些配置

### 1. SSH 密钥

- 私钥：`C:\Users\luogang\.ssh\id_ed25519`
- 公钥：`C:\Users\luogang\.ssh\id_ed25519.pub`
  ```
  ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIP05z3nvAJm6+z1Cvn+jD/j7Ql8ZFBjziSQBJ4cdIyNr Robie30@dsh
  ```
- 公钥已添加到 GitHub 账户（Settings → SSH and GPG keys）

### 2. SSH 配置 `C:\Users\luogang\.ssh\config`

```
Host github.com
    StrictHostKeyChecking accept-new
    HostName ssh.github.com
    Port 443
    User git
    IdentityFile ~/.ssh/id_ed25519
    IdentitiesOnly yes
```

作用：任何 `git@github.com:...` 的地址都会自动转到 `ssh.github.com:443`。

### 3. git 全局配置

```bash
git config --global core.sshCommand "C:/Windows/System32/OpenSSH/ssh.exe"
git config --global init.defaultBranch main
git config --global core.quotepath false
```

**`core.sshCommand` 是关键**：GitHub Desktop 自带的 git 会调用 MSYS 的 `ssh.exe`，
在受限沙箱里会报 `couldn't create signal pipe, Win32 error 5` 而失败；
改用 Windows 自带的 OpenSSH 后，沙箱内也能正常联网。

### 4. PATH

`C:\Users\luogang\AppData\Local\GitHubDesktop\app-3.7.1\resources\app\git\cmd`
已加入**用户级 PATH**，任何新开的终端都能直接用 `git`。

> 注意：GitHub Desktop 升级后路径里的版本号会变（如 `app-3.7.1` → 新版本），
> 届时需要把新路径替换进 PATH，或用 `where git` 确认。

### 5. 仓库

- 当前工作区 `C:\D\Deepseek\02电脑环境及工具` 已 `git init`，有首次提交
- `C:\D\GitHub\个人仓库` 的远程地址已从 HTTPS 改为 SSH：
  `https://github.com/Robie30/-.git` → `git@github.com:Robie30/-.git`

## 四、待办：新仓库首次推送

`C:\D\Deepseek\02电脑环境及工具` 的 origin 指向 `git@github.com:Robie30/fictional-carnival.git`，
但该仓库在 GitHub 上**还不存在**——网页上点 Create 会提示 `Couldn't check availability`，
因为新建仓库需要调用 HTTPS API，而它被封锁。

三种解法，任选其一：

1. **用手机流量**打开 `https://github.com/new` 建一个**空仓库**（名字 `fictional-carnival`，
   ​不要勾 README/.gitignore/license），然后执行：
   ```bash
   cd C:\D\Deepseek\02电脑环境及工具
   git push -u origin main
   ```
2. **推到已有仓库的新分支**（不需要任何网页操作）：
   ```bash
   cd C:\D\Deepseek\02电脑环境及工具
   git remote add alt git@github.com:Robie30/-.git
   git push alt main:dsh-workspace
   ```
3. **开代理/VPN 后**再建仓，并把代理配给 git：
   ```bash
   git config --global http.proxy http://127.0.0.1:端口
   ```
   （有代理后还可安装 `gh`，获得 PR/Issue 等 API 能力）

## 五、常见问题

**Q：`Could not read from remote repository` / `Permission denied (publickey)`**
先确认认证本身：
```bash
ssh -T git@github.com
```
- 返回 `Hi Robie30!` → 认证正常，问题在仓库地址或仓库不存在
- 返回 `Permission denied` → 公钥没加到账户，或 `~/.ssh/config` 被改

**Q：`couldn't create signal pipe, Win32 error 5`**
`core.sshCommand` 丢了。重新执行第三节第 3 条。

**Q：想恢复原来的 HTTPS 远程**
```bash
git -C "C:\D\GitHub\个人仓库" remote set-url origin https://github.com/Robie30/-.git
```

## 六、撤销本次系统改动

工作区 Windows 文件权限的修复有备份，可随时恢复：

```powershell
pwsh -NoProfile -File 'C:\D\Deepseek\acl-recovery\acl-backup-78a56975259240ddaf86c2c307a9a376.json.ps1' `
  -Path 'C:\D\Deepseek\02电脑环境及工具' `
  -AllowRoot 'C:\D\Deepseek\02电脑环境及工具' `
  -Restore 'C:\D\Deepseek\acl-recovery\acl-backup-78a56975259240ddaf86c2c307a9a376.json'
```

其他改动（SSH 密钥、`~/.ssh/config`、git 全局配置、PATH）都是新增配置，
如需撤销请自行删除对应文件/配置项。
