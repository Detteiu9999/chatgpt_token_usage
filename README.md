# Codex Usage（Windows常駐ウィジェット）

ChatGPTアカウントで利用するCodexの **5時間枠・1週間枠の残り割合** と、
**「利用上限のリセット」の保有残数** を常時表示します。
使用済み割合・回復予定日時、取得できる場合はリセット権の最短有効期限も表示します。

## 初回ログイン

### Claudeの利用枠を表示する

「Claudeへ」でClaude表示に切り替えます。「Codexへ」で戻れます。選択は次回起動にも引き継がれます。

1. Claudeデスクトップアプリ、またはClaude Code（CLI）をインストールしておきます。
2. ウィジェットの **「Claude連携」** を押します。Claude Code公式のログイン（`claude auth login`）が別ウィンドウで開きます。
3. 開いたブラウザーで、Claudeのサブスクリプション（Pro / Max）のアカウントでログインします。
4. 完了すると数秒で **5時間枠・週間枠の残り割合と回復時刻** を表示します。以後は自動で更新します。

取得には、Claude Codeを会話なしのヘッドレスで起動し、SDKの制御要求 `get_usage`（`/usage` と同じデータ）を
問い合わせます。モデルの呼び出しや会話履歴の保存は行わず、利用枠を消費しません。
ログイン情報はClaude Code自身が保持します（リセット権の取得だけは下記のとおりアクセストークンを読み取ります）。
Claude CodeはPATH上の `claude.exe`、`%USERPROFILE%\.local\bin\claude.exe`、Claudeデスクトップアプリ同梱のものの順に探します。
デスクトップアプリ内のClaude Codeとは別にログインが必要です（デスクトップアプリのログイン状態は共有されません）。
`get_usage` はClaude Code側で試験的とされているAPIのため、将来の更新で取得できなくなる可能性があります。
Claudeの更新間隔は最短120秒、リセット権は30分ごとです。頻繁に問い合わせるとclaude.aiが一時的に
応答を制限（HTTP 429）するため、取得に失敗したときは2分・4分・8分・15分と間隔を広げて再試行します。

ターミナル版Claude Codeを使う場合は、メニュー `⋯` →「ターミナル版のstatusLine連携を設定」で
[statusLine](https://code.claude.com/docs/en/statusline)からの受信値も予備として使えます
（保存先：`%LOCALAPPDATA%\CodexUsage\claude-usage.json`、保存するのは利用率と回復時刻だけ）。
既存の独自statusLineは上書きしません。解除するには `~/.claude/settings.json` の `statusLine` 項目を削除してください。
デスクトップアプリのCodeタブではstatusLineは実行されません。
ブラウザーだけで利用する場合は「使用状況 ↗」でClaude公式の使用状況を確認できます。

#### Claudeの無料リセット権（5時間枠のリセット）

利用枠の取得に成功するたびに、Claude Codeが保存したアクセストークン
（`~/.claude/.credentials.json` の `claudeAiOauth.accessToken`）を読み取り、
`https://api.anthropic.com/api/oauth/usage?cedar_ember=1` へ読み取り専用のGETを1回送ります。
トークンはその問い合わせの間だけメモリに置き、ログ・設定ファイルには保存しません。リセットの実行（消費）は行いません。
本アプリは自身の名前（`User-Agent: CodexUsage-widget`）で問い合わせ、Claude Codeを装いません。

サーバーが残数を返した場合は **自動取得** として、残数と最も近い有効期限（または次に使える日時）を表示します。
2026年12月時点では、Claude Code以外からの問い合わせには対象外（`ineligible_reason: "surface"`）と返るため、
実際には次の **手動記録** を表示します。この問い合わせ先は非公開の内部APIで、予告なく変わる可能性があります。

手動記録は「編集」で確認した残数を登録・更新します。
未登録は `—`、使い切った場合は `0 回` と表示し、空欄で記録を消去できます。
この値はアプリの設定に保存され、5時間枠・週間枠が回復しても自動では変化しません。

### Codexに接続する

1. `起動.cmd` または `CodexUsage.exe` を起動します。
2. **「接続 / ログイン」** を押します。
3. Windowsの**既定ブラウザー**でCodex公式のログイン・許可画面が開きます。
   いつもCodexで使用しているChatGPTアカウントで認証してください。
4. 認証が完了すると自動で使用量を取得します。ブラウザーのタブは閉じて構いません。

ログインは同梱の公式Codex CLI（0.165.0）のOAuth処理を使用します。
認証情報はWindows資格情報マネージャーに保存し、アクセストークンの更新もCodexが行います。
アプリ再起動後は保存済みの認証を使用します。サービス側で認証を失効された場合は再認証が必要です。

ログイン中はアプリからの使用量取得を停止し、公式コンポーネントの完了通知を待ちます。
専用Edgeの起動・DevTools接続・JavaScript注入・Cookieコピーは行いません。
以前のバージョンから更新した場合は、この公式認証を一度行ってください。

## 操作

- ヘッダーをドラッグ：位置を移動・保存
- タイトルバーの最小化、ウィジェットの `—`、`Esc`、`×`：タスクバーに残して最小化
- タスクバーのCodex Usageをクリック：復帰
- **`Ctrl + Alt + U`：最小化・通知領域への格納から再表示**（他アプリとのキー競合時を除く）
- メニューの「通知領域に格納」：通知領域のみで常駐
- 通知領域アイコンをダブルクリック：再表示
- `⋯` または右クリック：最前面、レイアウト（縦長・横長・横長下部表示）、自動起動、更新間隔（30/60/120/300秒）、終了
- `接続 / ログイン`：通常のブラウザーで公式認証を開始・再表示
- `使用状況 ↗`：通常のブラウザーでChatGPTの使用状況ページを開く
- 同じアプリを再起動：既存ウィジェットを再表示（二重起動しません）

横長表示は幅1080（Windowsの表示倍率に合わせて拡大）を基本とし、
5時間枠・1週間枠・リセット残数を横並びで大きく表示します。
高さはタイトルバー・枠を含め200px（表示倍率100%時）です。
メニューの `⋯` と最小化の `—` は下段の操作ボタンにまとめています。
画面の作業領域が狭い場合は、その幅に収めます。
「上部表示」と「下部表示」は表示内容・更新頻度が同じで、切り替え時の配置だけが異なります。
下部表示はタスクバーを除いた作業領域の下端に配置します。
ドラッグした位置は保存され、再起動・再表示時にも維持されます。
上部／下部を切り替えると、選んだ側へ移動します（端への固定・自動追従はしません）。

初期設定は **最前面表示、60秒ごとの自動更新** です。
通信エラー時は前回値と最終取得時刻を表示して自動再試行します。
取得できない項目は `—` と表示し、ゼロとして扱いません。
回復予定時刻を過ぎても、再取得成功までは残量を100%に書き換えません。

## インストール・Windows自動起動

`dist` 内の **`CodexUsage.exe` と `codex.exe` を同じフォルダーに置いて**実行します。

```powershell
.\dist\CodexUsage.exe --install
& "$env:LOCALAPPDATA\CodexUsage\bin\CodexUsage.exe"
```

- 本体：`%LOCALAPPDATA%\CodexUsage\bin\CodexUsage.exe`
- 公式コンポーネント：`%LOCALAPPDATA%\CodexUsage\bin\codex.exe`
- 自動起動：`HKCU\Software\Microsoft\Windows\CurrentVersion\Run` の `CodexUsage`
- 自動起動を解除：メニューのチェックをオフ、または `自動起動を解除.cmd`
- 起動中のアプリを終了：`CodexUsage.exe --quit`

現在のWindowsユーザーにインストールするため、管理者権限は不要です。

## データと取得方法

- 設定：`%LOCALAPPDATA%\CodexUsage\settings.json`
- 公式Codexの専用ホーム：`%LOCALAPPDATA%\CodexUsage\Auth`
- OAuth認証情報：Windows資格情報マネージャー（専用ホーム単位）
- 障害ログ：`%LOCALAPPDATA%\CodexUsage\app.log`（ローテーションあり）

公式Codexの `app-server --stdio` を子プロセスとして起動し、次のアカウントAPIを使用します。

- `account/login/start` / `account/login/completed`：通常のブラウザーでの公式OAuth
- `account/read`：保存済み認証の確認
- `account/rateLimits/read`：使用枠・リセット権の残数

会話・タスク・モデル推論は開始しません。パスワード・トークン・認証URLをアプリのログに出力しません。
表示する%はCodex側の利用上限の割合です。
公式APIの型定義：<https://github.com/openai/codex/tree/main/codex-rs/app-server-protocol>

## 開発・ビルド

Windows 10/11向け。Windows 11、Python 3.12で動作確認。
公式コンポーネントの取得用にNode.js/npmを使用します。

まず `runtime` フォルダーで `npm ci --ignore-scripts` を実行します。
次にプロジェクトルートで以下を実行してください。

```powershell
python -m pip install -r requirements.txt
python app.py
python -m unittest discover -s tests -v
python tools/check_ui.py
python tools/check_login.py
python tools/check_codex.py
python -m pip install pyinstaller
python tools/build.py
```

`check_codex.py` は一時ホームで公式OAuthの開始・キャンセルまで確認します。
テスト中に実アカウントの認証やブラウザーの自動操作は行いません。
`CodexUsage.exe --smoke-test` はサンプル値のUIを短時間表示して終了します。
インストール済みexeの最小化・再起動による復帰は `python tools/check_installed.py` で確認できます。
