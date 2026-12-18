/*
 * 币安 3 日线信号 · 手机手动版 —— Android 外壳
 * ============================================================================
 * 设计思路（为什么这么简单）：
 *   · 所有策略计算、3 日线合成、K 线绘制都在 web/ 里的 JavaScript 中；
 *     这个 Activity 只提供一个全屏 WebView 当容器，不依赖 AndroidX / Gradle。
 *   · WebView 从本地 assets/web/index.html 加载页面（无需服务器）。
 *   · 页面里的 JS 需要网络时调用 AndroidBridge.fetch(url, timeoutMs)：
 *     这里用 HttpURLConnection 发 HTTPS 请求，完全走 Android 系统网络。
 *     因此手机上的 Clash 只要在系统网络/VPN 层生效，请求自动走它；
 *     App 内不需要、也没有填写代理端口的入口（用户明确要求）。
 *   · 数据缓存通过 readFile/writeFile 写到 App 私有目录 files/cache/，
 *     不申请存储权限，也不写入共享存储。
 *   · 没有任何后台 Service、AlarmManager、WorkManager、推送或开机自启。
 *     只有用户点「开始扫描」按钮时才会发起网络请求。
 *
 * 安全边界：
 *   · fetch() 只允许访问 https://fapi.binance.com/fapi/v1/ 下的公开行情接口；
 *   · 不连接币安账户、不带任何 API Key、不下单；
 *   · 不允许页面导航到外部网站（WebViewClient 拦截）。
 * ============================================================================
 */
package com.biance.signals;

import android.app.Activity;
import android.graphics.Color;
import android.os.Bundle;
import android.util.Log;
import android.view.View;
import android.view.Window;
import android.webkit.ConsoleMessage;
import android.webkit.JavascriptInterface;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.regex.Pattern;

public class MainActivity extends Activity {
    private static final String TAG = "Biance3DSignal";
    private static final String HOME = "file:///android_asset/web/index.html";
    private static final String FAPI_PREFIX = "https://fapi.binance.com/fapi/v1/";
    private static final String CACHE_SUBDIR = "cache";
    private static final Pattern SAFE_FILE = Pattern.compile("[A-Za-z0-9_.-]{1,120}");

    private WebView webView;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        // 和页面一样的深色底，避免启动时白屏闪烁
        Window window = getWindow();
        window.setStatusBarColor(Color.parseColor("#0b0e13"));
        window.setNavigationBarColor(Color.parseColor("#0b0e13"));

        webView = new WebView(this);
        webView.setBackgroundColor(Color.parseColor("#0b0e13"));
        webView.setOverScrollMode(View.OVER_SCROLL_NEVER);
        webView.setVerticalScrollBarEnabled(false);
        webView.setHorizontalScrollBarEnabled(false);

        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);       // 本地页面需要 JS 做全部计算
        settings.setDomStorageEnabled(true);       // 页面内小状态（普通浏览器态兜底）用
        settings.setDatabaseEnabled(true);
        settings.setAllowFileAccess(true);         // 加载 assets/web 下的本地文件
        settings.setAllowContentAccess(false);
        settings.setJavaScriptCanOpenWindowsAutomatically(false);
        settings.setSupportMultipleWindows(false);
        settings.setSupportZoom(false);
        settings.setBuiltInZoomControls(false);
        settings.setDisplayZoomControls(false);
        settings.setMediaPlaybackRequiresUserGesture(true);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);
        // 只加载本地 asset；不给 file:// 页面跨源读任意网站/文件的能力。
        // 网络请求统一由 AndroidBridge.fetch() 发，不依赖 WebView 的 CORS。

        // 页面只和这个 Java 对象交互；名字必须和 app.js 中的 window.AndroidBridge 一致
        webView.addJavascriptInterface(new Bridge(), "AndroidBridge");

        // 只允许本地 asset 页面留在 WebView 里；外部链接一律拦掉（本 App 没有外链）
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                String url = request.getUrl().toString();
                return !url.startsWith("file:///android_asset/");
            }
        });

        // 把 JS console.error 输出到 logcat 方便排查（不弹出系统提示）
        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onConsoleMessage(ConsoleMessage consoleMessage) {
                Log.d(TAG, consoleMessage.message() + " @" + consoleMessage.sourceId()
                        + ":" + consoleMessage.lineNumber());
                Log.d(TAG, "JS " + consoleMessage.messageLevel() + ": " + consoleMessage.message());
                return true;
            }
        });

        setContentView(webView);
        webView.loadUrl(HOME);
    }

    /**
     * 系统返回键：先让页面关闭说明/详情弹层；没有弹层时才退出 Activity。
     * 页面在 app.js 暴露了 window.__androidBack() → true=已处理，false/异常=可以退出。
     */
    @Override
    public void onBackPressed() {
        if (webView == null) {
            MainActivity.this.finish();
            return;
        }
        webView.evaluateJavascript(
            "(function(){try{return !!(window.__androidBack && window.__androidBack());}catch(e){return false;}})()",
            new ValueCallback<String>() {
                @Override
                public void onReceiveValue(String value) {
                    if (!"true".equals(value)) {
                        MainActivity.this.finish();
                    }
                }
            });
    }

    @Override
    protected void onDestroy() {
        if (webView != null) {
            webView.removeJavascriptInterface("AndroidBridge");
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }

    // ======================================================================
    // 原生桥：网络 + 私有文件存储 + 扫描时保持亮屏
    // ======================================================================
    private final class Bridge {
        /**
         * 同步 HTTPS GET，供 JS 调用。
         *
         * @param url       只接受 https://fapi.binance.com/fapi/v1/ 开头的公开行情地址
         * @param timeoutMs 连接/读取超时（毫秒），由 JS 传 10000 或 25000
         * @return JSON 字符串：
         *   {"ok":true,"status":200,"body":"<原始响应>"}
         *   {"ok":false,"status":429,"body":"...","error":"..."}
         *
         * 为什么是同步的：此方法运行在 WebView 的 JavaBridge 私有后台线程，
         * 不占主线程；JS 侧调用前已经 await nextFrame() 让进度先画出来。
         * 单线程顺序拉 41 个币足够快，还天然避免并发限流。
         */
        @JavascriptInterface
        public String fetch(String url, int timeoutMs) {
            JSONObject out = new JSONObject();
            HttpURLConnection conn = null;
            try {
                if (url == null || !url.startsWith(FAPI_PREFIX)) {
                    out.put("ok", false);
                    out.put("status", 0);
                    out.put("error", "只允许访问币安公开行情接口");
                    return out.toString();
                }
                int timeout = Math.max(3000, Math.min(timeoutMs, 60000));
                URL u = new URL(url);
                conn = (HttpURLConnection) u.openConnection();
                conn.setRequestMethod("GET");
                conn.setConnectTimeout(timeout);
                conn.setReadTimeout(timeout);
                conn.setInstanceFollowRedirects(true);
                conn.setUseCaches(false);
                conn.setRequestProperty("Accept", "application/json");
                conn.setRequestProperty("User-Agent", "Biance3DSignal-Android/1.0");

                int code = conn.getResponseCode();
                InputStream in = (code >= 400) ? conn.getErrorStream() : conn.getInputStream();
                String body = in == null ? "" : readStream(in);
                out.put("ok", code >= 200 && code < 300);
                out.put("status", code);
                out.put("body", body);
                if (code < 200 || code >= 300) {
                    out.put("error", "HTTP " + code);
                }
            } catch (Exception e) {
                try {
                    out.put("ok", false);
                    out.put("status", 0);
                    out.put("error", (e.getMessage() == null || e.getMessage().isEmpty())
                            ? e.getClass().getSimpleName() : e.getMessage());
                } catch (Exception ignored) { /* JSONObject.put 不会实际失败 */ }
            } finally {
                if (conn != null) conn.disconnect();
            }
            return out.toString();
        }

        /**
         * 读取 App 私有 cache 目录下的文本文件；不存在/读失败返回 null。
         * 文件名只允许 A-Z a-z 0-9 _ . -，阻止路径穿越。
         */
        @JavascriptInterface
        public String readFile(String name) {
            File f = safeCacheFile(name);
            if (f == null || !f.isFile()) return null;
            try (FileInputStream in = new FileInputStream(f)) {
                return readStream(in);
            } catch (Exception e) {
                Log.w(TAG, "readFile " + name + " failed: " + e);
                return null;
            }
        }

        /**
         * 原子写入：先写 .tmp 再 rename，避免写到一半 App 被杀留下损坏 JSON。
         * 仅写 App 私有数据目录，不需要任何存储权限。
         */
        @JavascriptInterface
        public boolean writeFile(String name, String content) {
            File f = safeCacheFile(name);
            if (f == null) return false;
            File tmp = new File(f.getParentFile(), f.getName() + ".tmp");
            try (FileOutputStream out = new FileOutputStream(tmp)) {
                out.write(content.getBytes(StandardCharsets.UTF_8));
                out.flush();
                out.getFD().sync();
            } catch (Exception e) {
                Log.w(TAG, "writeFile " + name + " failed: " + e);
                //noinspection ResultOfMethodCallIgnored
                tmp.delete();
                return false;
            }
            boolean ok = tmp.renameTo(f);
            // Android/Linux 上 rename 会原子替换已有文件；若不支持覆盖再退回到“删旧换新”。
            // 先尝试 rename 是为了哪怕失败也保留旧的缓存文件，不会出现“旧的已删、新没写进去”。
            if (!ok && f.exists() && f.delete()) {
                ok = tmp.renameTo(f);
            }
            if (!ok) {
                //noinspection ResultOfMethodCallIgnored
                tmp.delete();
            }
            return ok;
        }

        /** 扫描期间保持屏幕常亮；结束时恢复系统默认。只影响当前可见的 Activity。 */
        @JavascriptInterface
        public void setScanning(boolean on) {
            runOnUiThread(new Runnable() {
                @Override public void run() {
                    if (webView != null) webView.setKeepScreenOn(on);
                }
            });
        }
    }

    private File cacheDir() {
        File dir = new File(getFilesDir(), CACHE_SUBDIR);
        if (!dir.exists()) {
            //noinspection ResultOfMethodCallIgnored
            dir.mkdirs();
        }
        return dir;
    }

    private File safeCacheFile(String name) {
        if (name == null || !SAFE_FILE.matcher(name).matches() || name.contains("..")) return null;
        return new File(cacheDir(), name);
    }

    /** 读取整个流为 UTF-8 字符串（网页 JSON 都很小，单次读入足够）。 */
    private static String readStream(InputStream in) throws Exception {
        ByteArrayOutputStream buf = new ByteArrayOutputStream();
        byte[] chunk = new byte[8192];
        int n;
        while ((n = in.read(chunk)) != -1) buf.write(chunk, 0, n);
        return new String(buf.toByteArray(), StandardCharsets.UTF_8);
    }
}
