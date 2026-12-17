# PSU-Charger（出荷充電アプリ）

量産品のリチウムイオン電池を、出荷前に SOC 約 30% にそろえるアプリです。
PC から直流安定化電源を制御して CC-CV 充電し、終了電流になったら自動で止めます。
結果はロット番号・製造番号とひも付けて CSV に記録します。

- 対応 OS: Windows 10 / 11（64bit）
- 配布: フォルダ 1 つ（`PSU-Charger.exe`・`config.ini`・`recipes.json`）。インストール・管理者権限は不要
- 通信: USB 仮想 COM（COM ポートの自動検出）または LAN（生ソケット）。NI-VISA などは使いません

---

## 1. 作業者向け: 使い方

1. `PSU-Charger.exe` をダブルクリックして起動します。電源とは自動で接続します
   - 上の「電源」欄が緑の「接続済み」になれば OK です
   - 赤で「電源に接続できません…」と出たら、電源の電源スイッチとケーブルを確認して［再接続］を押します
2. レシピを選びます（前回のレシピが選ばれた状態で起動します）
3. ロット番号を入力します（ロットが変わるまで残ります）
4. 製造番号を入力します（バーコードリーダーでも、キーボードでも入力できます）
5. 電池をつなぎ、［スタート］を押します
   - ［スタート］が押せないときは、ボタンの左に赤字で理由が出ます
   - 同じロットで充電済み（OK）の製造番号だと確認が出ます
6. 自動で止まると、画面全体に **OK（緑）** または **NG（赤）** が出てブザーが鳴ります
   - OK: 短いブザー 1 回 / NG: 長いブザー 3 回。NG のときは理由も出ます
7. ［確認］を押して電池を外します。製造番号の欄が空になるので、次の電池の製造番号を入力します（4 に戻る）

途中で止めたいときは［停止］を押します（確認なしですぐ止まり、NG／手動停止 になります）。

### NG の理由

| 表示 | 意味 | 対処の例 |
|---|---|---|
| 開始電圧範囲外 | 出力 ON から 2 秒後の電圧がレシピの範囲外 | 電池がつながっているか確認。過放電の電池・SOC の高い電池は技術担当へ |
| タイマー超過 | 充電時間がレシピの上限を超えた | 技術担当へ |
| 容量超過 | 充電容量がレシピの上限を超えた | 技術担当へ |
| 電圧異常 | 電圧が CV 電圧 + 0.05 V を超えた | 技術担当へ |
| 通信異常 | 電源から 3 回続けて応答がない | ケーブルを確認して［再接続］ |
| 手動停止 | ［停止］を押した、または充電中にアプリを閉じた | - |
| 設定確認エラー | 電源に設定した値を読み戻したら違っていた（出力は ON にしていません） | 技術担当へ |

---

## 2. 技術担当向け

### 2.1 フォルダの中身

```
PSU-Charger\
  PSU-Charger.exe
  _internal\          （exe が使うファイル。触らない）
  config.ini          接続先・保存先の設定
  recipes.json        レシピ（技術担当が作って配布）
  state.json          前回のロット番号とレシピ（アプリが自動で作る）
  log\                ログ保存先（既定）
    app.log
    <ロット番号>\
      <製造番号>_YYYYMMDD_HHMMSS.csv     1 回分の時系列
      summary_<ロット番号>.csv            ロット内の結果一覧
```

別の PC へはこのフォルダごとコピーすれば動きます（`state.json` と `log` はコピーしなくてかまいません）。

### 2.2 config.ini（UTF-8 / CRLF）

```ini
[device]
interface = usb        ; usb（USB 仮想 COM）/ lan / sim（模擬電源）
model = generic_scpi   ; 電源の機種
port = auto            ; auto または COM3 など
idn_match = <機種名の一部>  ; *IDN? の応答に含まれる文字列（大文字小文字は区別しない）
baudrate = 9600        ; USB 仮想 COM の通信設定（機種に合わせる）
bytesize = 8
parity = N             ; N / E / O
stopbits = 1
lan_ip = 192.168.0.100
lan_port = 5025
timeout_s = 0.5        ; 1 回の問い合わせの応答待ち [秒]

[app]
log_dir = log
```

- **USB 仮想 COM・`port = auto`**: COM ポートを順に開いて `*IDN?` を送り、応答に `idn_match` を含むポートを使います。COM ポート番号を調べる必要はありません。`idn_match` は必ず書いてください（空だとエラー）。Bluetooth の COM ポートは調べません
- **LAN**: `lan_ip` と `lan_port` を書きます。電源と PC は社内ネットワーク（DHCP）経由でつなぎ、PC の IP 設定は変えません。電源の IP は固定にする（DHCP 予約など）ことをおすすめします
- **log_dir**: 相対パス（既定の `log`）はアプリのフォルダからの位置で、なければ自動で作ります。絶対パス・共有フォルダ（`\\server\share\charge_log` など）は**フォルダが存在しないとエラー**にします（共有フォルダにつながっていないのに、ローカルに作ってしまうのを防ぐため）
- 書き換えたらアプリを再起動してください

### 2.3 recipes.json（UTF-8 / LF）

```json
{
  "file_version": "2026-12-16-01",
  "recipes": [
    {
      "name": "ModelX_SOC30",
      "cv_voltage_V": 3.750,
      "cc_current_A": 0.500,
      "term_current_A": 0.025,
      "timer_limit_min": 120,
      "capacity_limit_mAh": 600,
      "start_voltage_min_V": 3.000,
      "start_voltage_max_V": 3.700,
      "ovp_V": 3.900
    }
  ]
}
```

| キー | 意味 | 検査 |
|---|---|---|
| `file_version` | レシピファイル版。ファイルを更新するたびに変える。全結果に記録されます | 必須 |
| `name` | レシピ名（プルダウンに出る名前） | 必須・重複不可 |
| `cv_voltage_V` | CV 電圧（SOC 30% 相当の電圧） | 2.5〜4.4 V |
| `cc_current_A` | CC 電流 | 終了電流より大きい |
| `term_current_A` | 終了電流（CV 中にこれ以下が 5 秒続いたら正常終了） | 0 より大きい |
| `timer_limit_min` | タイマー上限 [分] | 0 より大きい |
| `capacity_limit_mAh` | 充電容量上限 [mAh] | 0 より大きい |
| `start_voltage_min_V` / `start_voltage_max_V` | 開始電圧の下限 / 上限（出力 ON から 2 秒後の電圧で判定） | 下限 ＜ 上限 ＜ CV 電圧 |
| `ovp_V` | 電源の過電圧保護 | CV 電圧より大きい |

- ファイルがない・JSON として読めない・`file_version` や `recipes` がない場合は、スタートできません
- 一部のレシピだけ検査に通らない場合、そのレシピは一覧に出ず、画面にどの項目が悪いかが出ます（app.log にも残ります）
- 開始電圧の上限は、出力 ON 直後に CC 電流で電圧が少し上がる分（電池の内部抵抗 × CC 電流）を見込んで決めてください（仕様 Q-10）

### 2.4 ログ

- **時系列 CSV**: 先頭に `項目,値` 形式でロット番号・製造番号・レシピ名・レシピファイル版・アプリ版・電源 IDN、空行のあとに `時刻,経過時間,電圧,電流,充電容量,モード` を 1 秒ごとに追記
- **summary CSV**: 1 回の充電ごとに 1 行（開始時刻〜PC 名の 16 列）
- どちらも UTF-8 BOM 付き・CRLF なので、Excel でそのまま開けます
- **Excel で開いたまま充電しても止まりません**。書けなかった行はメモリに保持し、閉じた後にまとめて書きます。充電終了時にも開かれたままだと、同じフォルダに `…_未保存分_YYYYMMDD_HHMMSS.csv` という別名で保存し、結果画面に警告を出します。重複チェックは別名保存した summary も見ます
- **app.log**: 接続・送受信エラー・終了理由などの動作ログ

### 2.5 電源の機種を決めたら（Q-01）

機種に依存する部分は `psu_charger/device/models.py` だけにまとめてあります。

1. `GenericScpi` のコマンド（`VOLT`・`CURR`・`VOLT:PROT`・`OUTP`・`MEAS:VOLT?`・`MEAS:CURR?`・`STAT:OPER:COND?`）を取扱説明書と照らし合わせます
2. 特に **CV/CC 状態のビット位置（`CV_BIT` / `CC_BIT`）は機種ごとに違う**ので、必ず確認してください（仮に bit 8 = CV、bit 10 = CC）
3. 違う場合は `PsuModel` を継承したクラスを作って `MODELS` に登録し、config.ini の `model` に書きます
4. 下の「動作確認コマンド」で 1 つずつ確かめます

### 2.6 動作確認コマンド（ソースから実行）

```bat
python -m psu_charger.cli ports                 rem COM ポートの一覧
python -m psu_charger.cli idn                   rem config.ini の設定で接続し *IDN? を表示
python -m psu_charger.cli set 3.75 0.5 3.9      rem CV・CC・OVP を設定して読み戻す
python -m psu_charger.cli on                    rem 出力 ON
python -m psu_charger.cli monitor 10            rem 1 秒ごとに 10 回読む
python -m psu_charger.cli off                   rem 出力 OFF
python -m psu_charger.cli -v raw "MEAS:VOLT?"   rem コマンドをそのまま送る（-v で送受信を表示）
```

---

## 3. 開発者向け

### 3.1 準備と実行

```bat
py -3.11 -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt
python -m psu_charger            rem アプリ起動（--windowed で最大化しない、--app-dir で設定フォルダ指定）
python -m pytest -q              rem 自動テスト
```

GitHub Actions（`.github/workflows/test.yml`）でも、プッシュ・PR ごとに Windows（Python 3.11 / 3.13）と Linux で自動テストを実行します。

### 3.2 実機なしで試す（模擬電源）

- config.ini の `interface = sim` にすると、アプリの中の模擬電源で動きます（`[simulator]` で電池の容量・初期 SOC・内部抵抗・未接続を設定。既定は 60 mAh で 2〜3 分で終わります）
- LAN 経路を試すときは、模擬電源を TCP サーバとして起動し、config.ini を `interface = lan`・`lan_ip = 127.0.0.1`・`idn_match = PSU-SIM` にします

```bat
python -m psu_charger.device.simulator --port 5025 --capacity 60
```

### 3.3 exe の作成（M6）

Windows で `build.bat` を実行すると、テストのあと `dist\PSU-Charger\` に配布用フォルダができます（exe・config.ini・recipes.json・README.md）。

GitHub Actions でも、テストが通ったあとに Windows で exe をビルドし、模擬電源で起動できることを確かめてから、配布用フォルダを成果物（Artifacts、`PSU-Charger-<コミット>`、30 日間保存）としてアップロードします。Actions の実行結果の画面からダウンロードできます。

### 3.4 リリースの手順

1. `psu_charger/__init__.py` の `__version__` を上げる（summary CSV の「アプリ版」に記録される）
2. `CHANGELOG.md` に `## v<版>` の項目を書く
3. main にマージしてから、同じ版のタグ（例: `v1.0.1`）を main のコミットに付けてプッシュする

タグをプッシュすると GitHub Actions がテスト・exe ビルド・起動確認をして、GitHub の Releases に `PSU-Charger-v<版>.zip` を添付したリリースを作ります。タグとアプリ版が一致しない、CHANGELOG に項目がない、のどちらかなら失敗します。タグに `-` が入る版（`v1.1.0-rc.1` など）はプレリリースになります。

### 3.5 ソースの構成

| ファイル | 役割 |
|---|---|
| `psu_charger/device/models.py` | **機種依存部分**（コマンド・応答の解釈） |
| `psu_charger/device/transport.py` | 通信路（USB 仮想 COM / LAN） |
| `psu_charger/device/psu.py` | 電源の操作と接続（COM ポート自動検出） |
| `psu_charger/device/simulator.py` | 模擬電源（電池モデル付き） |
| `psu_charger/charger.py` | 充電シーケンスと終了・異常判定 |
| `psu_charger/csvlog.py` | 時系列 / summary CSV、重複チェック、保存先の確認 |
| `psu_charger/session.py` | 1 回分の充電（シーケンス＋CSV） |
| `psu_charger/recipes.py` / `inputs.py` / `config.py` / `state.py` | レシピ検査・入力チェック・設定・前回値 |
| `psu_charger/gui/` | 作業者画面 |
| `psu_charger/cli.py` | 動作確認コマンド |

### 3.6 仕様の解釈・追加した動作

- **正常終了の判定（F-04 / 9章 / AC-09）**: 「CV で電流 ≦ 終了電流」の状態が 5 秒続いたら（最初に満たした測定から 5 秒後の測定で＝6 回連続）正常終了。F-04 の「5 回続けて（5 秒）」と AC-09 の「5〜6 秒で OFF」の両方を満たすため、時間で判定しています（測定周期のゆらぎ分 0.25 秒の余裕あり）。途中で一度でも外れたら数え直し
- **開始前チェック（F-05）**: 出力 ON から 2 秒後の測定で判定。それまでの 2 秒間は電圧異常の判定をしません（SOC の高い電池を「電圧異常」ではなく「開始電圧範囲外」と正しく分類するため。この間も電源の OVP は効いています）。summary の「開始時電圧」はこの 2 秒後の電圧です
- **充電容量**: 測定のたびに 電流 × 前回の測定からの実測間隔 ÷ 3.6 を足します。通信の取りこぼしがあっても間隔は実測なので積算は崩れません
- **充電時間**: 出力 ON から最後に測定できた時刻まで
- **通信異常**: 測定（電圧・電流・状態の 3 問い合わせ）が 3 回続けて失敗したら。1 回の応答待ちは `timeout_s`（既定 0.5 秒）なので、ケーブルを抜いてから約 3 秒で NG になります
- **追加 1: 設定の読み戻し**: 出力 ON の前に CV 電圧・CC 電流・OVP を読み戻して確かめ、違っていたら出力を ON にせず NG（設定確認エラー）にします
- **追加 2: 接続時に出力 OFF**: 接続したら、前回の状態にかかわらず出力を OFF にします
- **追加 3: レシピの検査**: 仕様の検査に加え、終了電流・タイマー・容量上限が 0 以下、開始電圧の下限 ≧ 上限、レシピ名の重複も除外します
- **追加 4: IME 無効**: ロット番号・製造番号の欄は日本語入力を無効にしています（IME オンのままバーコードを読んで全角になるのを防ぐ）。前後の空白は取り除きます
- **バーコード**: Enter を受けたら欄を全選択にするだけで、自動スタートはしません（Q-12 暫定）。続けて読めば上書きされます
- **出力 OFF の保証（8章）**: 充電処理は `finally` で出力 OFF。ウィンドウを閉じるときは充電を止めて後始末が済んでから閉じ、アプリ終了時にももう一度出力 OFF を送ります。出力 OFF を送れなかった場合（通信異常時など）は結果画面に警告を出します

### 3.7 受け入れ基準と確認方法

| ID | 確認 |
|---|---|
| AC-03, 04, 05, 07, 09, 10, 11 | 自動テスト（`tests/`）。AC-06 も保存・復元部分は自動テストあり |
| AC-01, 02, 08, 12, 13, 16, 17 | 実機で手動確認（AC-12・13 の判定ロジックは模擬電源の自動テストあり） |
| AC-14, 15 | 手動（Excel）。形式・ロック時の保持と別名保存は自動テストあり |
