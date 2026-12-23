package id.hiroki.prsocialbot;

import android.app.Activity;
import android.content.SharedPreferences;
import android.os.Bundle;
import android.os.PowerManager;
import android.view.View;
import android.webkit.CookieManager;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.Random;

public class MainActivity extends Activity {
    private WebView web;
    private TextView logView;
    private EditText apiKeyInput, usernameInput, maxTasksInput;
    private volatile boolean running = false;
    private PowerManager.WakeLock wakeLock;
    private final Random rnd = new Random();

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        SharedPreferences prefs = getSharedPreferences("bot", MODE_PRIVATE);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(24, 24, 24, 24);

        TextView title = new TextView(this);
        title.setText("Bot PR.SOCIAL");
        title.setTextSize(22);
        root.addView(title);

        apiKeyInput = new EditText(this);
        apiKeyInput.setHint("API key pr.social (prsa_...)");
        apiKeyInput.setInputType(129); // password, tidak tampil di layar
        apiKeyInput.setText(prefs.getString("api_key", ""));
        root.addView(apiKeyInput);

        usernameInput = new EditText(this);
        usernameInput.setHint("Username Instagram (tanpa @)");
        usernameInput.setText(prefs.getString("username", ""));
        root.addView(usernameInput);

        maxTasksInput = new EditText(this);
        maxTasksInput.setHint("Jumlah task (test: 3)");
        maxTasksInput.setInputType(2);
        maxTasksInput.setText("3");
        root.addView(maxTasksInput);

        LinearLayout row = new LinearLayout(this);
        Button loginBtn = new Button(this); loginBtn.setText("1. Login IG");
        Button checkBtn = new Button(this); checkBtn.setText("2. Cek Akun");
        Button startBtn = new Button(this); startBtn.setText("3. Start");
        Button stopBtn = new Button(this); stopBtn.setText("Stop");
        row.addView(loginBtn); row.addView(checkBtn);
        row.addView(startBtn); row.addView(stopBtn);
        root.addView(row);

        web = new WebView(this);
        WebSettings ws = web.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, true);
        web.setWebViewClient(new WebViewClient());
        web.addJavascriptInterface(new JsBridge(), "AndroidBridge");
        web.setLayoutParams(new LinearLayout.LayoutParams(-1, 900));
        root.addView(web);

        logView = new TextView(this);
        logView.setTextSize(12);
        ScrollView scroll = new ScrollView(this);
        scroll.addView(logView);
        root.addView(scroll);
        setContentView(root);

        loginBtn.setOnClickListener(v -> {
            save(prefs);
            web.setVisibility(View.VISIBLE);
            web.loadUrl("https://www.instagram.com/accounts/login/");
            log("Login IG di jendela ini sampai masuk beranda, lalu tekan Cek Akun.");
        });
        checkBtn.setOnClickListener(v -> { save(prefs); new Thread(this::checkAccount).start(); });
        startBtn.setOnClickListener(v -> {
            save(prefs);
            if (running) { log("Bot sudah jalan."); return; }
            running = true;
            acquireWake();
            new Thread(this::runBot).start();
        });
        stopBtn.setOnClickListener(v -> { running = false; log("Stop diminta, bot berhenti sesudah task berjalan."); });
        log("Urutan: Login IG -> Cek Akun -> Start. API key & username tersimpan di HP ini saja.");
    }

    private void save(SharedPreferences p) {
        p.edit().putString("api_key", apiKeyInput.getText().toString().trim())
                .putString("username", usernameInput.getText().toString().trim().replace("@", ""))
                .apply();
    }

    private void acquireWake() {
        try {
            PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
            wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "prsocial:bot");
            wakeLock.acquire(4 * 60 * 60 * 1000L);
        } catch (Exception ignored) { }
    }

    private void log(String msg) {
        String line = "[" + new SimpleDateFormat("HH:mm:ss", Locale.US).format(new Date()) + "] " + msg + "\n";
        runOnUiThread(() -> logView.append(line));
    }

    private String igCookies() {
        String c = CookieManager.getInstance().getCookie("https://www.instagram.com");
        return c == null ? "" : c;
    }

    private String cookieValue(String cookies, String name) {
        for (String pair : cookies.split(";")) {
            String[] kv = pair.trim().split("=", 2);
            if (kv.length == 2 && kv[0].equals(name)) return kv[1];
        }
        return "";
    }

    private String userAgent() {
        final String[] ua = {""};
        runOnUiThread(() -> ua[0] = web.getSettings().getUserAgentString());
        try { Thread.sleep(150); } catch (InterruptedException ignored) { }
        return ua[0].replace("; wv", ""); // samarkan tanda WebView
    }

    private static class Resp { int code; String body; }

    private Resp http(String method, String url, String body, String cookies, String ua, boolean igHeaders) throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(url).openConnection();
        conn.setRequestMethod(method);
        conn.setConnectTimeout(30000); conn.setReadTimeout(30000);
        conn.setRequestProperty("User-Agent", ua);
        conn.setRequestProperty("Accept-Language", "id-ID,id;q=0.9,en;q=0.8");
        java.util.regex.Matcher m = java.util.regex.Pattern.compile("Chrome/(\\d+)").matcher(ua);
        if (m.find()) {
            String v = m.group(1);
            conn.setRequestProperty("sec-ch-ua", "\"Chromium\";v=\"" + v + "\", \"Google Chrome\";v=\"" + v + "\", \"Not-A.Brand\";v=\"99\"");
            conn.setRequestProperty("sec-ch-ua-mobile", "?1");
            conn.setRequestProperty("sec-ch-ua-platform", "\"Android\"");
        }
        if (cookies != null && !cookies.isEmpty()) conn.setRequestProperty("Cookie", cookies);
        if (igHeaders) {
            conn.setRequestProperty("X-CSRFToken", cookieValue(cookies, "csrftoken"));
            conn.setRequestProperty("X-IG-App-ID", "936619743392459");
            conn.setRequestProperty("X-Requested-With", "XMLHttpRequest");
            conn.setRequestProperty("Origin", "https://www.instagram.com");
            conn.setRequestProperty("Referer", "https://www.instagram.com/");
        }
        if (body != null) {
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json");
            try (OutputStream os = conn.getOutputStream()) { os.write(body.getBytes(StandardCharsets.UTF_8)); }
        }
        Resp r = new Resp();
        r.code = conn.getResponseCode();
        InputStream in = r.code >= 400 ? conn.getErrorStream() : conn.getInputStream();
        StringBuilder sb = new StringBuilder();
        if (in != null) try (BufferedReader br = new BufferedReader(new InputStreamReader(in, StandardCharsets.UTF_8))) {
            String l; while ((l = br.readLine()) != null) sb.append(l);
        }
        r.body = sb.toString();
        return r;
    }

    private String api(String method, String path, JSONObject body) throws Exception {
        String key = apiKeyInput.getText().toString().trim();
        String sep = path.contains("?") ? "&" : "?";
        Resp r = http(method, "https://api.pr.social/api/v1" + path + sep + "api_token=" + URLEncoder.encode(key, "UTF-8"),
                body == null ? null : body.toString(), null, userAgent(), false);
        return r.body;
    }


    private final java.util.Map<String, java.util.concurrent.CompletableFuture<String>> jsWaiters =
            new java.util.concurrent.ConcurrentHashMap<>();

    public class JsBridge {
        @android.webkit.JavascriptInterface
        public void result(String id, String value) {
            java.util.concurrent.CompletableFuture<String> f = jsWaiters.remove(id);
            if (f != null) f.complete(value);
        }
    }

    private String igFetch(String method, String path) throws Exception {
        String id = java.util.UUID.randomUUID().toString();
        java.util.concurrent.CompletableFuture<String> f = new java.util.concurrent.CompletableFuture<>();
        jsWaiters.put(id, f);
        String js = "(async()=>{try{const r=await fetch('" + path + "',{method:'" + method + "',credentials:'include',"
                + "headers:{'X-CSRFToken':(document.cookie.match(/csrftoken=([^;]+)/)||[])[1]||'',"
                + "'X-IG-App-ID':'936619743392459','X-Requested-With':'XMLHttpRequest'}});"
                + "const t=await r.text();AndroidBridge.result('" + id + "',r.status+' '+t.slice(0,2000));}"
                + "catch(e){AndroidBridge.result('" + id + "','ERR '+e);}})()";
        runOnUiThread(() -> web.evaluateJavascript(js, null));
        return f.get(40, java.util.concurrent.TimeUnit.SECONDS);
    }

    private void checkAccount() {
        try {
            String cookies = igCookies();
            if (!cookies.contains("sessionid")) { log("Belum login IG di aplikasi ini. Tekan Login IG dulu."); return; }
            String r = igFetch("GET", "/api/v1/accounts/current_user/");
            log("Instagram: " + r.substring(0, Math.min(220, r.length())));
            log("pr.social services OK: " + api("GET", "/services", null).substring(0, 120));
        } catch (Exception e) { log("Error cek: " + e.getMessage()); }
    }

    private boolean shield(String body) {
        return body.contains("feedback_required") || body.contains("checkpoint_required")
                || body.contains("action blocked") || body.contains("challenge_required");
    }

    private long shortcodeToMediaId(String code) {
        String alpha = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
        long mid = 0;
        for (char c : code.toCharArray()) mid = mid * 64 + alpha.indexOf(c);
        return mid;
    }

    private void sleepSec(int sec) throws InterruptedException {
        for (int i = 0; i < sec && running; i++) Thread.sleep(1000);
    }

    private void runBot() {
        try {
            String username = usernameInput.getText().toString().trim().replace("@", "");
            int maxTasks = 3;
            try { maxTasks = Integer.parseInt(maxTasksInput.getText().toString().trim()); } catch (Exception ignored) { }
            String cookies = igCookies();
            if (!cookies.contains("sessionid")) { log("Belum login IG. Stop."); running = false; return; }
            String ua = userAgent();
            log("Bot mulai. Target " + maxTasks + " task, akun @" + username);

            JSONObject add = new JSONObject().put("platform", "instagram")
                    .put("usernames", new JSONArray().put(username));
            log("Link akun: " + api("POST", "/accounts/add", add));

            String confirm = api("GET", "/accounts/confirm?usernames=" + username + "&post=1", null);
            log("Confirm: " + confirm);
            JSONObject cj = new JSONObject(confirm);
            JSONArray accts = cj.optJSONArray("accounts");
            if (accts != null && accts.length() > 0) {
                JSONObject a = accts.getJSONObject(0);
                String postUrl = a.optString("post_url", "");
                if (!"confirmed".equals(a.optString("state")) && !postUrl.isEmpty()) {
                    String code = postUrl.replaceAll("/+$", "");
                    code = code.substring(code.lastIndexOf('/') + 1);
                    String like = igFetch("POST", "/api/v1/media/" + shortcodeToMediaId(code) + "/like/");
                    log("Like penanda: " + like.substring(0, Math.min(160, like.length())));
                    if (shield(like)) { log("SHIELD saat confirm. Berhenti."); running = false; return; }
                    sleepSec(20);
                    log("Confirm sesudah like: " + api("GET", "/accounts/confirm?usernames=" + username, null));
                }
            }

            int done = 0;
            while (running && done < maxTasks) {
                boolean follow = rnd.nextInt(100) < 80;
                int serviceId = follow ? 1 : 2;
                JSONObject req = new JSONObject().put("service_id", serviceId).put("count", 1);
                JSONObject got = new JSONObject(api("POST", "/getOrders", req));
                JSONArray orders = got.optJSONArray("orders");
                if (orders == null || orders.length() == 0) {
                    log("Order kosong (" + got + "). Tunggu 60 detik.");
                    sleepSec(60); continue;
                }
                JSONObject order = orders.getJSONObject(0);
                String url = order.optString("url", "");
                log("Order " + (follow ? "follow" : "like") + " " + url + " reward $" + order.optDouble("reward"));
                boolean ok = false;
                if (follow) {
                    String target = url.replaceAll("/+$", "");
                    target = target.substring(target.lastIndexOf('/') + 1);
                    String prof = igFetch("GET", "/api/v1/users/web_profile_info/?username=" + target);
                    if (shield(prof)) { log("SHIELD profil. Berhenti total."); break; }
                    String uid = new JSONObject(prof.substring(prof.indexOf(' ')+1)).getJSONObject("data").getJSONObject("user").getString("id");
                    String r = igFetch("POST", "/api/v1/friendships/create/" + uid + "/");
                    log("Follow: " + r.substring(0, Math.min(160, r.length())));
                    if (shield(r)) { log("SHIELD follow. Berhenti total."); break; }
                    ok = r.startsWith("200");
                } else {
                    String code = url.replaceAll("/+$", "");
                    code = code.substring(code.lastIndexOf('/') + 1);
                    String r = igFetch("POST", "/api/v1/media/" + shortcodeToMediaId(code) + "/like/");
                    log("Like: " + r.substring(0, Math.min(160, r.length())));
                    if (shield(r)) { log("SHIELD like. Berhenti total."); break; }
                    ok = r.startsWith("200");
                }
                if (ok) {
                    JSONObject rep = new JSONObject().put("reports", new JSONArray().put(
                            new JSONObject().put("order_id", order.get("order_id")).put("account", username)));
                    log("Report: " + api("POST", "/report", rep));
                    done++;
                    log("Selesai " + done + "/" + maxTasks);
                } else {
                    log("Eksekusi gagal, order tidak dilaporkan.");
                }
                if (done < maxTasks && running) {
                    int delay = follow ? 55 + rnd.nextInt(31) : 25 + rnd.nextInt(18);
                    log("Jeda " + delay + " detik...");
                    sleepSec(delay);
                }
            }
            log("Bot berhenti. Task selesai: " + done);
        } catch (Exception e) {
            log("Error bot: " + e);
        } finally {
            running = false;
            if (wakeLock != null && wakeLock.isHeld()) wakeLock.release();
        }
    }
}
