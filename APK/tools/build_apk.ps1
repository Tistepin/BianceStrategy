# ============================================================================
# 币安 3 日线信号 · 手机手动版 —— 一键构建 APK（不需要 Gradle / Android Studio）
# ============================================================================
# 前置条件：
#   1. JDK 17（只用来跑 javac / keytool / apksigner / d8；JDK 14 太旧，建议 17）
#   2. Android SDK：platforms\android-34\android.jar 和 build-tools\34.0.0
#      （只有 build-tools 与 platform 两个目录即可，不需要 Android Studio/Gradle）
#
# 用法（示例）：
#   powershell -ExecutionPolicy Bypass -File APK\tools\build_apk.ps1 `
#       -Sdk "C:\path\to\android-sdk" -Jdk "C:\path\to\jdk17"
#
# 脚本做的事：
#   复制 web/ → 临时 assets → aapt2 编译资源并链接 → javac 编译 MainActivity
#   → d8 转 classes.dex → 加入 APK → zipalign → apksigner 签名（首次自动生成 keystore）
#   → 输出到 APK\release\Biance3DSignal-v1.0.0.apk 并校验签名。
# 不会修改 live/、re/ 或任何策略文件；build/ 中间目录可随时删除。
# ============================================================================
param(
    [string]$Sdk = $env:ANDROID_SDK_ROOT,
    [string]$Jdk = $env:JAVA_HOME,
    [string]$WorkDir = "",
    [string]$VersionName = "1.0.0",
    [int]$VersionCode = 1,
    [string]$StorePass = "biance3dsignal",
    [string]$KeyAlias = "biance"
)

# 原生工具（javac/aapt2）把“已过时 API”等提示写到 stderr，Windows PowerShell 5.1
# 在 ErrorActionPreference=Stop 时会把它误当成终止错误。这里改为 Continue，
# 每一步都用 $LASTEXITCODE 明确检查成败。
$ErrorActionPreference = "Continue"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
try { [Console]::InputEncoding = [System.Text.Encoding]::UTF8 } catch {}

if ([string]::IsNullOrWhiteSpace($Sdk) -or -not (Test-Path -LiteralPath $Sdk)) {
    throw "未找到 Android SDK。请传 -Sdk ""<android-sdk目录>"" 或设置 ANDROID_SDK_ROOT。"
}
if ([string]::IsNullOrWhiteSpace($Jdk) -or -not (Test-Path -LiteralPath $Jdk)) {
    throw "未找到 JDK17。请传 -Jdk ""<jdk17目录>"" 或设置 JAVA_HOME。"
}

$apkRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$android = Join-Path $apkRoot "android"
$web = Join-Path $apkRoot "web"
# 中间文件放在系统临时目录，避免在项目目录里留下几十 MB 的构建垃圾。
# （本机 aapt2 对 F: 盘直接写文件会报 WinError 13，因此中转目录必须可写，也可以用 -WorkDir 指定。）
if ([string]::IsNullOrWhiteSpace($WorkDir)) {
    $work = Join-Path ([System.IO.Path]::GetTempPath()) "biance-apk-build"
} else {
    $work = $WorkDir
}
$release = Join-Path $apkRoot "release"
$bt = Join-Path $Sdk "build-tools\34.0.0"
$androidJar = Join-Path $Sdk "platforms\android-34\android.jar"
$aapt2 = Join-Path $bt "aapt2.exe"
$d8 = Join-Path $bt "d8.bat"
$zipalign = Join-Path $bt "zipalign.exe"
$apksigner = Join-Path $bt "apksigner.bat"
$javac = Join-Path $Jdk "bin\javac.exe"
$keytool = Join-Path $Jdk "bin\keytool.exe"
$java = Join-Path $Jdk "bin\java.exe"
$src = Join-Path $android "src\com\biance\signals\MainActivity.java"
$manifest = Join-Path $android "AndroidManifest.xml"
$res = Join-Path $android "res"
$keystore = Join-Path $android "biance-release.p12"
$outApk = Join-Path $work "Biance3DSignal-v$VersionName.apk"
$finalApk = Join-Path $release "Biance3DSignal-v$VersionName.apk"

foreach ($f in @($aapt2, $d8, $zipalign, $apksigner, $androidJar, $javac, $keytool, $java, $src, $manifest, $res)) {
    if (-not (Test-Path -LiteralPath $f)) { throw "构建所需文件不存在：$f" }
}

# 构建工具会调用 java，所以临时把 JDK17 放到进程 PATH / JAVA_HOME
$env:JAVA_HOME = $Jdk
$env:Path = (Join-Path $Jdk "bin") + ";" + $env:Path

Write-Host "[1/8] 清理并准备构建目录…"
if (Test-Path -LiteralPath $work) { Remove-Item -LiteralPath $work -Recurse -Force }
$assetsDir = Join-Path $work "assets"
$assetsWeb = Join-Path $assetsDir "web"
$classes = Join-Path $work "classes"
$dexout = Join-Path $work "dexout"
New-Item -ItemType Directory -Force -Path $assetsWeb, $classes, $dexout, $release | Out-Null
Copy-Item -Path (Join-Path $web "*") -Destination $assetsWeb -Recurse -Force

Write-Host "[2/8] aapt2 编译资源…"
$resZip = Join-Path $work "compiled-res.zip"
& $aapt2 compile --dir $res -o $resZip
if ($LASTEXITCODE -ne 0) { throw "aapt2 compile 失败：$LASTEXITCODE" }

Write-Host "[3/8] aapt2 链接资源 + 打包 assets…"
$unsigned = Join-Path $work "unsigned-base.apk"
& $aapt2 link -o $unsigned -I $androidJar --manifest $manifest `
    -A $assetsDir --auto-add-overlay `
    --min-sdk-version 26 --target-sdk-version 34 `
    --version-code $VersionCode --version-name $VersionName $resZip
if ($LASTEXITCODE -ne 0) { throw "aapt2 link 失败：$LASTEXITCODE" }

Write-Host "[4/8] javac 编译 MainActivity.java…"
& $javac -encoding UTF-8 -source 8 -target 8 -Xlint:-options `
    -bootclasspath $androidJar -classpath $androidJar -d $classes $src
if ($LASTEXITCODE -ne 0) { throw "javac 失败：$LASTEXITCODE" }

Write-Host "[5/8] d8 生成 classes.dex…"
# d8 只接受 .class/.jar/zip，不直接接受目录 → 先用 jar 打包再用 d8
$jar = Join-Path $work "classes.jar"
& (Join-Path $Jdk "bin\jar.exe") cf $jar -C $classes .
if ($LASTEXITCODE -ne 0) { throw "jar 打包 classes 失败：$LASTEXITCODE" }
& $d8 --lib $androidJar --min-api 26 --output $dexout $jar
if ($LASTEXITCODE -ne 0) { throw "d8 失败：$LASTEXITCODE" }
$dex = Join-Path $dexout "classes.dex"
if (-not (Test-Path -LiteralPath $dex)) { throw "没有生成 classes.dex" }

Write-Host "[6/8] 把 classes.dex 加入 APK…"
# 用 Python 的 zipfile 向 aapt2 产出的 APK 追加 classes.dex（等价于 zip 更新）
$addDex = @"
import sys, zipfile
apk, dex = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(apk, 'a', zipfile.ZIP_DEFLATED) as z:
    z.write(dex, 'classes.dex')
"@
& python -c $addDex $unsigned $dex
if ($LASTEXITCODE -ne 0) { throw "加入 classes.dex 失败" }

Write-Host "[7/8] zipalign + 生成签名密钥（首次）+ apksigner 签名…"
$aligned = Join-Path $work "aligned.apk"
& $zipalign -f -p 4 $unsigned $aligned
if ($LASTEXITCODE -ne 0) { throw "zipalign 失败：$LASTEXITCODE" }

if (-not (Test-Path -LiteralPath $keystore)) {
    # 自用签名：不发布应用商店；以后升级 APK 必须用同一份 keystore 才能覆盖安装。
    $tmpKs = Join-Path $work "biance-release.p12"
    & $keytool -genkeypair -v -noprompt -keystore $tmpKs -storetype PKCS12 `
        -alias $KeyAlias -keyalg RSA -keysize 2048 -validity 36500 `
        -storepass $StorePass -keypass $StorePass `
        -dname "CN=Biance3D Signal,O=Personal,C=CN"
    if ($LASTEXITCODE -ne 0) { throw "生成 keystore 失败：$LASTEXITCODE" }
    Copy-Item -LiteralPath $tmpKs -Destination $keystore -Force
}
if (Test-Path -LiteralPath $outApk) { Remove-Item -LiteralPath $outApk -Force }
& $apksigner sign --ks $keystore --ks-key-alias $KeyAlias `
    --ks-pass "pass:$StorePass" --key-pass "pass:$StorePass" `
    --out $outApk $aligned
if ($LASTEXITCODE -ne 0) { throw "apksigner 签名失败：$LASTEXITCODE" }

Write-Host "[8/8] 校验签名与产物…"
& $apksigner verify --verbose --print-certs $outApk
if ($LASTEXITCODE -ne 0) { throw "APK 签名校验失败" }
Copy-Item -LiteralPath $outApk -Destination $finalApk -Force
$hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $finalApk).Hash.ToLower()
$shaFile = "$finalApk.sha256"
[System.IO.File]::WriteAllText($shaFile, "$hash  $(Split-Path -Leaf $outApk)`n", (New-Object System.Text.UTF8Encoding($false)))
Write-Host ""
Write-Host "APK：$finalApk" -ForegroundColor Green
Write-Host "大小：$((Get-Item -LiteralPath $finalApk).Length) 字节"
Write-Host "SHA256：$hash"
Write-Host "已写入：$shaFile"
