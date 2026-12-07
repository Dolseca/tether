package app.tether.phone;

import android.Manifest;
import android.app.Activity;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.ContentValues;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Insets;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.MediaStore;
import android.speech.RecognitionListener;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;
import android.view.WindowInsets;
import android.webkit.JavascriptInterface;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.util.ArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Tether for Android: a full-screen WebView on the Tether app served by your PC, plus the phone things a web
 * page can't do on plain http: the microphone (Android's speech recogniser), the clipboard, notifications,
 * sharing to the PC, downloads, and updating itself from GitHub.
 */
public class MainActivity extends Activity {
    private static final String SETUP = "file:///android_asset/setup.html";
    private static final int REQ_MIC = 1, REQ_NOTIF = 2, REQ_FILE = 3, REQ_CALLS = 4;
    private boolean pendingCallAsk;   // after turning on the phone link: may the PC decline calls?
    private static final String CH_ALERTS = "alerts", CH_FILES = "files";

    static MainActivity current;

    private final Handler main = new Handler(Looper.getMainLooper());
    private WebView web;
    private volatile String pageUrl = "";
    private volatile String appBase = "";   // origin of the PC page now loaded, "" on the setup screen
    private boolean resumed;
    private boolean askedNotif;
    private int notifId = 100;

    private SpeechRecognizer sr;
    private int srSession;
    private String[] pendingListen;          // {lang, interim} waiting for the mic permission / for the app to be open
    private ValueCallback<Uri[]> fileCb;
    private volatile boolean recStop;
    private volatile int recSession;
    private boolean pendingRecord;           // waiting for the mic permission

    // ------------------------------------------------------------------ lifecycle
    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        current = this;
        createChannels();

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(0xFF070B12);
        root.setOnApplyWindowInsetsListener((v, insets) -> {
            Insets bars = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            Insets ime = insets.getInsets(WindowInsets.Type.ime());
            v.setPadding(bars.left, bars.top, bars.right, Math.max(bars.bottom, ime.bottom));
            return WindowInsets.CONSUMED;
        });
        web = new WebView(this);
        web.setBackgroundColor(0xFF070B12);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setSupportMultipleWindows(false);
        s.setUserAgentString(s.getUserAgentString() + " TetherAndroid/" + appVersion());
        web.addJavascriptInterface(new Bridge(), "TetherAndroid");
        web.setWebViewClient(new Client());
        web.setWebChromeClient(new Chrome());
        web.setDownloadListener((url, ua, disposition, mime, length) -> download(url, disposition, mime));
        root.addView(web, new FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT));
        setContentView(root);

        if (!handleLink(getIntent())) openStart();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleLink(intent);
    }

    @Override
    protected void onResume() {
        super.onResume();
        resumed = true;
        web.onResume();
        if (pendingRecord && checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            pendingRecord = false;
            record();
        }
        if (pendingListen != null && checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            String[] p = pendingListen;
            pendingListen = null;
            listen(p[0], Boolean.parseBoolean(p[1]));
        }
        if (pendingCallAsk && PhoneLink.enabled(this)) {
            pendingCallAsk = false;
            askCallPermission();
        }
        if (!appBase.isEmpty()) Updater.auto(this);
    }

    private void askCallPermission() {
        if (checkSelfPermission(Manifest.permission.ANSWER_PHONE_CALLS) != PackageManager.PERMISSION_GRANTED)
            requestPermissions(new String[] {Manifest.permission.ANSWER_PHONE_CALLS}, REQ_CALLS);
    }

    @Override
    protected void onPause() {
        resumed = false;
        cancelListening(true);
        recStop = true;
        web.onPause();   // stops animations while the app is in the background (the connection to the PC stays)
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        if (current == this) current = null;
        if (sr != null) sr.destroy();
        web.destroy();
        super.onDestroy();
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        web.evaluateJavascript("(window.onNativeBack&&window.onNativeBack())===true", handled -> {
            if (!"true".equals(handled)) moveTaskToBack(true);
        });
    }

    // ------------------------------------------------------------------ pages
    private void openStart() {
        Pairing p = Pairing.load(this);
        if (p.ok()) loadApp(p.base);
        else loadSetup("");
    }

    void loadApp(String base) {
        Pairing p = Pairing.load(this);
        appBase = base;
        web.loadUrl(base + "/?app=android#t=" + Uri.encode(p.token));
    }

    void loadSetup(String mode) {
        appBase = "";
        web.loadUrl(SETUP + (mode.isEmpty() ? "" : "#" + mode));
    }

    private boolean onSetup() {
        return pageUrl.startsWith(SETUP);
    }

    private boolean onApp() {
        String b = appBase;
        return !b.isEmpty() && (pageUrl.equals(b) || pageUrl.startsWith(b + "/"));
    }

    void js(String code) {
        main.post(() -> { if (web != null) web.evaluateJavascript(code, null); });
    }

    static String q(String s) {
        return JSONObject.quote(s == null ? "" : s);
    }

    static void notifyUpdateState() {
        MainActivity a = current;
        if (a != null && a.onApp()) a.js("window.onAppUpdate&&onAppUpdate(" + q(Updater.state) + "," + q(Updater.latest) + ")");
    }

    String appVersion() {
        try {
            return getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
        } catch (Exception e) {
            return "?";
        }
    }

    private class Client extends WebViewClient {
        @Override
        public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest req) {
            String url = req.getUrl().toString();
            String b = appBase;
            if (url.startsWith(SETUP) || (!b.isEmpty() && (url.equals(b) || url.startsWith(b + "/")))) return false;
            if (url.startsWith("tether:")) { handleLink(new Intent(Intent.ACTION_VIEW, req.getUrl())); return true; }
            try {   // other links (GitHub, ntfy://, maps...) open in their own apps
                startActivity(new Intent(Intent.ACTION_VIEW, req.getUrl()).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            } catch (Exception e) {
                Toast.makeText(MainActivity.this, "No app can open that link", Toast.LENGTH_SHORT).show();
            }
            return true;
        }

        @Override
        public void onPageStarted(WebView v, String url, android.graphics.Bitmap icon) {
            pageUrl = url;
        }

        @Override
        public void onPageFinished(WebView v, String url) {
            pageUrl = url;
            if (onApp() && !askedNotif && Build.VERSION.SDK_INT >= 33
                    && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                askedNotif = true;
                requestPermissions(new String[] {Manifest.permission.POST_NOTIFICATIONS}, REQ_NOTIF);
            }
        }

        @Override
        public void onReceivedError(WebView v, WebResourceRequest req, WebResourceError err) {
            // The PC is off, asleep, or on another network: show the "can't reach your PC" screen (it retries).
            if (req.isForMainFrame() && !appBase.isEmpty()) loadSetup("offline");
        }
    }

    private class Chrome extends WebChromeClient {
        @Override
        public boolean onConsoleMessage(android.webkit.ConsoleMessage m) {
            if (m.messageLevel() == android.webkit.ConsoleMessage.MessageLevel.ERROR)
                android.util.Log.w("Tether", m.message() + " @" + m.sourceId() + ":" + m.lineNumber());
            return true;
        }

        @Override
        public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> cb, FileChooserParams params) {
            if (fileCb != null) fileCb.onReceiveValue(null);
            fileCb = cb;
            try {
                Intent i = params.createIntent();
                if (params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE) i.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                startActivityForResult(i, REQ_FILE);
                return true;
            } catch (Exception e) {
                fileCb = null;
                return false;
            }
        }
    }

    @Override
    @SuppressWarnings("deprecation")
    protected void onActivityResult(int req, int result, Intent data) {
        if (req != REQ_FILE) { super.onActivityResult(req, result, data); return; }
        if (fileCb == null) return;
        Uri[] picked = null;
        if (result == RESULT_OK && data != null) {
            if (data.getClipData() != null) {
                ClipData cd = data.getClipData();
                picked = new Uri[cd.getItemCount()];
                for (int i = 0; i < cd.getItemCount(); i++) picked[i] = cd.getItemAt(i).getUri();
            } else if (data.getData() != null) {
                picked = new Uri[] {data.getData()};
            }
        }
        fileCb.onReceiveValue(picked);
        fileCb = null;
    }

    @Override
    public void onRequestPermissionsResult(int req, String[] perms, int[] res) {
        if (req != REQ_MIC) return;
        boolean ok = res.length > 0 && res[0] == PackageManager.PERMISSION_GRANTED;
        if (pendingRecord) {
            pendingRecord = false;
            if (ok) record();
            else { js("__tetherSR.error('not-allowed')"); js("__tetherSR.end()"); }
            return;
        }
        String[] p = pendingListen;
        pendingListen = null;
        if (ok && p != null) listen(p[0], Boolean.parseBoolean(p[1]));
        else if (!ok) { js("__tetherSR.error('not-allowed')"); js("__tetherSR.end()"); }
    }

    // ------------------------------------------------------------------ pairing links
    private static final Pattern TOKEN = Pattern.compile("[#&?]t=([^&\\s#]+)");

    /** tether://pair?u=...&t=...&p=... from the QR code on the PC. Returns true if it was one. */
    private boolean handleLink(Intent i) {
        if (i == null || !Intent.ACTION_VIEW.equals(i.getAction()) || i.getData() == null) return false;
        Uri u = i.getData();
        if (!"tether".equals(u.getScheme())) return false;
        String base = Net.normalize(u.getQueryParameter("u"));
        String token = u.getQueryParameter("t");
        String pub = u.getQueryParameter("p");
        loadSetup("linking");
        new Thread(() -> connectWithToken(base, pub == null ? "" : pub.replaceAll("/+$", ""), token), "tether-link").start();
        return true;
    }

    /** Checks a token against the PC and saves the pairing. Runs off the main thread. */
    private void connectWithToken(String base, String pub, String token) {
        if (token == null || token.isEmpty() || (base.isEmpty() && pub.isEmpty())) {
            js("onClaimError('That link has no pairing code in it.')");
            return;
        }
        String works = !base.isEmpty() && Net.tokenWorks(base, token) ? base : (!pub.isEmpty() && Net.tokenWorks(pub, token) ? pub : "");
        if (works.isEmpty()) {
            js("onClaimError('Couldn\\'t reach your PC with that link. Is Tether running and are you on the same Wi-Fi?')");
            return;
        }
        JSONObject h = Net.hello(works, 4000);
        new Pairing(base.isEmpty() ? works : base, pub, token, h == null ? "" : h.optString("host")).save(this);
        main.post(() -> loadApp(works));
    }

    // ------------------------------------------------------------------ speech
    void listen(String lang, boolean interim) {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            pendingListen = new String[] {lang, String.valueOf(interim)};
            requestPermissions(new String[] {Manifest.permission.RECORD_AUDIO}, REQ_MIC);
            return;
        }
        if (!resumed) { pendingListen = new String[] {lang, String.valueOf(interim)}; return; }
        if (!SpeechRecognizer.isRecognitionAvailable(this)) {
            js("__tetherSR.error('service-not-allowed')");
            js("__tetherSR.end()");
            return;
        }
        if (sr == null) sr = SpeechRecognizer.createSpeechRecognizer(this);
        else sr.cancel();
        final int session = ++srSession;
        final boolean[] ended = {false};
        sr.setRecognitionListener(new RecognitionListener() {
            private boolean live() { return session == srSession && !ended[0]; }
            private void finish(String error) {
                if (!live()) return;
                ended[0] = true;
                if (error != null) js("__tetherSR.error(" + q(error) + ")");
                js("__tetherSR.end()");
            }
            private String first(Bundle b) {
                ArrayList<String> r = b == null ? null : b.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION);
                return r == null || r.isEmpty() ? "" : r.get(0);
            }
            @Override public void onReadyForSpeech(Bundle b) { if (live()) js("__tetherSR.start()"); }
            @Override public void onBeginningOfSpeech() {}
            @Override public void onRmsChanged(float db) {}
            @Override public void onBufferReceived(byte[] buf) {}
            @Override public void onEndOfSpeech() {}
            @Override public void onEvent(int type, Bundle b) {}
            @Override public void onPartialResults(Bundle b) {
                String t = first(b);
                if (live() && !t.isEmpty()) js("__tetherSR.result(" + q(t) + ",false)");
            }
            @Override public void onResults(Bundle b) {
                String t = first(b);
                if (live() && !t.isEmpty()) js("__tetherSR.result(" + q(t) + ",true)");
                finish(t.isEmpty() ? "no-speech" : null);
            }
            @Override public void onError(int code) {
                String e;
                switch (code) {
                    case SpeechRecognizer.ERROR_NO_MATCH:
                    case SpeechRecognizer.ERROR_SPEECH_TIMEOUT: e = "no-speech"; break;
                    case SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS: e = "not-allowed"; break;
                    case SpeechRecognizer.ERROR_NETWORK:
                    case SpeechRecognizer.ERROR_NETWORK_TIMEOUT:
                    case SpeechRecognizer.ERROR_SERVER: e = "network"; break;
                    case SpeechRecognizer.ERROR_AUDIO: e = "audio-capture"; break;
                    default: e = "aborted";
                }
                finish(e);
            }
        });
        Intent it = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH);
        it.putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM);
        it.putExtra(RecognizerIntent.EXTRA_LANGUAGE, lang);
        it.putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, interim);
        it.putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1);
        sr.startListening(it);
    }

    // ------------------------------------------------------------------ hearing on the PC
    /** Records what you say (16 kHz, until you stop talking) and lets the PC's Whisper hear it: English and
     *  Arabic told apart by themselves, far more accurate than the phone's own recogniser. */
    void record() {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            pendingRecord = true;
            requestPermissions(new String[] {Manifest.permission.RECORD_AUDIO}, REQ_MIC);
            return;
        }
        recStop = true;   // a recording already running ends
        final int session = ++recSession;
        new Thread(() -> runRecord(session), "tether-rec").start();
    }

    private void runRecord(int session) {
        final int rate = 16000, frame = 480;     // 30 ms frames
        AudioRecord ar;
        try {
            int min = AudioRecord.getMinBufferSize(rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
            ar = new AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, rate, AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT, Math.max(min, rate * 2));
            if (ar.getState() != AudioRecord.STATE_INITIALIZED) throw new IllegalStateException("mic busy");
        } catch (Exception e) {
            js("__tetherSR.error('audio-capture')");
            js("__tetherSR.end()");
            return;
        }
        recStop = false;
        ByteArrayOutputStream pcm = new ByteArrayOutputStream(rate * 2 * 8);
        short[] buf = new short[frame];
        byte[] bytes = new byte[frame * 2];
        double floor = -1;
        boolean speech = false;
        int voicedMs = 0, silentMs = 0, elapsed = 0;
        try {
            ar.startRecording();
            js("__tetherSR.start()");
            while (!recStop && session == recSession && elapsed < 20000) {
                int n = ar.read(buf, 0, frame);
                if (n <= 0) continue;
                double sum = 0;
                for (int i = 0; i < n; i++) {
                    sum += (double) buf[i] * buf[i];
                    bytes[2 * i] = (byte) buf[i];
                    bytes[2 * i + 1] = (byte) (buf[i] >> 8);
                }
                pcm.write(bytes, 0, n * 2);
                elapsed += n * 1000 / rate;
                double rms = Math.sqrt(sum / n);
                // a noise floor that follows the room, and speech = clearly louder than it
                if (floor < 0) floor = rms;
                else if (!speech || rms < floor) floor = rms < floor ? rms : floor * 0.995 + rms * 0.005;
                boolean loud = rms > Math.max(floor * 2.8, 260);
                if (loud) { voicedMs += 30; silentMs = 0; if (voicedMs >= 150) speech = true; }
                else { voicedMs = Math.max(0, voicedMs - 15); if (speech) silentMs += 30; }
                if (speech && silentMs >= 900) break;           // you stopped talking
                if (!speech && elapsed > 7000) break;           // nothing said
                if (elapsed % 90 == 0) js("window.__tetherLevel&&__tetherLevel(" + Math.min(1.0, rms / 5000.0) + ")");
            }
        } finally {
            try { ar.stop(); } catch (Exception ignored) { /* already stopped */ }
            ar.release();
        }
        if (session != recSession) return;
        if (!speech && !recStop) { js("__tetherSR.error('no-speech')"); js("__tetherSR.end()"); return; }
        js("window.__tetherHearing&&__tetherHearing()");
        String text = "", err = "network";
        try {
            Pairing p = Pairing.load(this);
            String base = appBase.isEmpty() ? p.base : appBase;
            java.net.HttpURLConnection con = Net.open(base + "/api/hear", 6000);
            con.setReadTimeout(40000);
            try {
                byte[] data = pcm.toByteArray();
                con.setRequestMethod("POST");
                con.setDoOutput(true);
                con.setRequestProperty("Content-Type", "audio/l16; rate=16000");
                con.setRequestProperty("X-Tether-Token", p.token);
                con.setFixedLengthStreamingMode(data.length);
                try (OutputStream out = con.getOutputStream()) { out.write(data); }
                int st = con.getResponseCode();
                JSONObject j = new JSONObject(Net.read(st < 400 ? con.getInputStream() : con.getErrorStream(), 1 << 20));
                if (st == 200) text = j.optString("text");
                else if (st == 503) err = "pc-busy";
            } finally {
                con.disconnect();
            }
        } catch (Exception e) {
            android.util.Log.w("Tether", "hear on PC: " + e);
        }
        if (session != recSession) return;
        if (!text.isEmpty()) js("__tetherSR.result(" + q(text) + ",true)");
        else if ("pc-busy".equals(err)) js("__tetherSR.error('pc-busy')");
        else js("__tetherSR.error(" + q(speech ? "no-match" : "no-speech") + ")");
        js("__tetherSR.end()");
    }

    void cancelListening(boolean tellPage) {
        boolean wasLive = sr != null;
        srSession++;
        if (sr != null) sr.cancel();
        if (tellPage && wasLive && onApp()) { js("__tetherSR.error('aborted')"); js("__tetherSR&&__tetherSR.end()"); }
    }

    // ------------------------------------------------------------------ notifications & downloads
    private void createChannels() {
        NotificationManager nm = getSystemService(NotificationManager.class);
        NotificationChannel alerts = new NotificationChannel(CH_ALERTS, "Claude and Nova alerts", NotificationManager.IMPORTANCE_HIGH);
        alerts.setDescription("When Claude finishes or needs you, while the Tether app is open in the background");
        nm.createNotificationChannel(alerts);
        nm.createNotificationChannel(new NotificationChannel(CH_FILES, "Files from your PC", NotificationManager.IMPORTANCE_DEFAULT));
    }

    void notify(String channel, String title, String text) {
        Intent open = new Intent(this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent pi = PendingIntent.getActivity(this, 0, open, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Notification n = new Notification.Builder(this, channel)
                .setSmallIcon(R.drawable.ic_stat)
                .setColor(0xFF38D6FF)
                .setContentTitle(title)
                .setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(text))
                .setContentIntent(pi)
                .setAutoCancel(true)
                .build();
        try {
            getSystemService(NotificationManager.class).notify(notifId++, n);
        } catch (SecurityException ignored) {
            // notifications are turned off for Tether
        }
    }

    /** Saves a file from the PC into Downloads (works on plain http, which Android's DownloadManager may refuse). */
    private void download(String url, String disposition, String mime) {
        String b = appBase;
        if (b.isEmpty() || !url.startsWith(b + "/")) return;
        String name = URLUtil.guessFileName(url, disposition, mime);
        Toast.makeText(this, "Saving " + name + "…", Toast.LENGTH_SHORT).show();
        new Thread(() -> {
            try {
                HttpURLConnection con = Net.open(url, 8000);
                con.setReadTimeout(120000);
                try {
                    if (con.getResponseCode() != 200) throw new IllegalStateException("HTTP " + con.getResponseCode());
                    ContentValues v = new ContentValues();
                    v.put(MediaStore.Downloads.DISPLAY_NAME, name);
                    if (mime != null && !mime.isEmpty()) v.put(MediaStore.Downloads.MIME_TYPE, mime);
                    v.put(MediaStore.Downloads.IS_PENDING, 1);
                    Uri dest = getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, v);
                    if (dest == null) throw new IllegalStateException("no Downloads folder");
                    try (InputStream in = con.getInputStream(); OutputStream out = getContentResolver().openOutputStream(dest)) {
                        byte[] chunk = new byte[65536];
                        int n;
                        while ((n = in.read(chunk)) > 0) out.write(chunk, 0, n);
                    }
                    v.clear();
                    v.put(MediaStore.Downloads.IS_PENDING, 0);
                    getContentResolver().update(dest, v, null, null);
                } finally {
                    con.disconnect();
                }
                notify(CH_FILES, "Saved to Downloads", name);
                main.post(() -> Toast.makeText(this, "Saved to Downloads: " + name, Toast.LENGTH_SHORT).show());
            } catch (Exception e) {
                main.post(() -> Toast.makeText(this, "Couldn't save " + name + ": " + e.getMessage(), Toast.LENGTH_LONG).show());
            }
        }, "tether-download").start();
    }

    // ------------------------------------------------------------------ the bridge
    /** window.TetherAndroid. Pairing calls work only on the built-in setup screen; phone calls only on your PC's page. */
    public final class Bridge {
        // --- setup screen
        @JavascriptInterface
        public String pairState() {
            if (!onSetup()) return "{}";
            Pairing p = Pairing.load(MainActivity.this);
            try {
                return new JSONObject().put("paired", p.ok()).put("host", p.host).put("base", p.base)
                        .put("version", appVersion()).toString();
            } catch (Exception e) {
                return "{}";
            }
        }

        @JavascriptInterface
        public void scan() {
            if (!onSetup()) return;
            new Thread(() -> {
                Net.scan(MainActivity.this, Net.DEFAULT_PORT, (base, h) -> js("onFound(" + q(base) + "," + h + ")"));
                js("onScanDone()");
            }, "tether-scan").start();
        }

        @JavascriptInterface
        public void claim(String baseIn, String code) {
            if (!onSetup()) return;
            String base = Net.normalize(baseIn);
            new Thread(() -> {
                try {
                    JSONObject body = new JSONObject().put("code", code.replaceAll("\\D", ""))
                            .put("device", Build.MANUFACTURER + " " + Build.MODEL);
                    Net.Resp r = Net.postJson(base + "/pair/claim", null, body, 8000);
                    JSONObject j = r.json();
                    if (r.status != 200) {
                        js("onClaimError(" + q(j.optString("error", "The PC said no (" + r.status + ")")) + ")");
                        return;
                    }
                    JSONObject urls = j.optJSONObject("urls");
                    String pub = urls == null ? "" : urls.optString("public", "").replaceAll("/+$", "");
                    new Pairing(base, pub, j.getString("token"), j.optString("host")).save(MainActivity.this);
                    main.post(() -> loadApp(base));
                } catch (Exception e) {
                    js("onClaimError(" + q("Couldn't reach the PC: " + e.getMessage()) + ")");
                }
            }, "tether-claim").start();
        }

        /** Typed address: a pairing link (with #t=...) connects at once; a bare address asks for the code. */
        @JavascriptInterface
        public void manual(String text) {
            if (!onSetup()) return;
            String t = text == null ? "" : text.trim();
            if (t.startsWith("tether:")) { main.post(() -> handleLink(new Intent(Intent.ACTION_VIEW, Uri.parse(t)))); return; }
            new Thread(() -> {
                String base = Net.normalize(t);
                Matcher m = TOKEN.matcher(t);
                if (base.isEmpty()) { js("onClaimError('That doesn\\'t look like an address.')"); return; }
                if (m.find()) { connectWithToken(base, "", Uri.decode(m.group(1))); return; }
                JSONObject h = Net.hello(base, 4000);
                if (h == null) js("onClaimError(" + q("No Tether at " + base + ". Is it running on the PC?") + ")");
                else js("onFound(" + q(base) + "," + h + ");pick(" + q(base) + ")");
            }, "tether-manual").start();
        }

        /** The PC didn't answer: try the saved addresses, then look for the same PC on this Wi-Fi. */
        @JavascriptInterface
        public void reconnect() {
            if (!onSetup()) return;
            new Thread(() -> {
                Pairing p = Pairing.load(MainActivity.this);
                if (!p.ok()) { js("onReconnectFailed()"); return; }
                String r = p.reachable();
                if (r.isEmpty() && !p.host.isEmpty()) {
                    int port = Uri.parse(p.base).getPort();
                    final String[] hit = {""};
                    Net.scan(MainActivity.this, port > 0 ? port : Net.DEFAULT_PORT, (base, h) -> {
                        if (h.optString("host").equalsIgnoreCase(p.host) && Net.tokenWorks(base, p.token)) {
                            synchronized (hit) { if (hit[0].isEmpty()) hit[0] = base; }
                        }
                    });
                    synchronized (hit) { r = hit[0]; }
                    if (!r.isEmpty()) p.withBase(r).save(MainActivity.this);
                }
                final String go = r;
                if (go.isEmpty()) js("onReconnectFailed()");
                else main.post(() -> loadApp(go));
            }, "tether-reconnect").start();
        }

        @JavascriptInterface
        public void forget() {
            if (!onSetup()) return;
            Pairing.clear(MainActivity.this);
            main.post(() -> loadSetup(""));
        }

        // --- your PC's page
        @JavascriptInterface
        public String appVersion() {
            return MainActivity.this.appVersion();
        }

        @JavascriptInterface
        public String readClip() {
            if (!onApp()) return "";
            final String[] out = {""};
            final CountDownLatch done = new CountDownLatch(1);
            main.post(() -> {   // the clipboard must be read on the main thread while the app is in front
                try {
                    ClipboardManager cm = getSystemService(ClipboardManager.class);
                    ClipData cd = cm.getPrimaryClip();
                    if (cd != null && cd.getItemCount() > 0) {
                        CharSequence t = cd.getItemAt(0).coerceToText(MainActivity.this);
                        out[0] = t == null ? "" : t.toString();
                    }
                } catch (Exception ignored) {
                    // nothing readable
                }
                done.countDown();
            });
            try { done.await(2, TimeUnit.SECONDS); } catch (InterruptedException ignored) { Thread.currentThread().interrupt(); }
            return out[0];
        }

        @JavascriptInterface
        public void writeClip(String text) {
            if (!onApp()) return;
            main.post(() -> getSystemService(ClipboardManager.class).setPrimaryClip(ClipData.newPlainText("Tether", text)));
        }

        @JavascriptInterface
        public void listen(String lang, boolean interim) {
            if (onApp()) main.post(() -> MainActivity.this.listen(lang, interim));
        }

        @JavascriptInterface
        public void stopListening() {
            if (onApp()) main.post(() -> { if (sr != null) sr.stopListening(); });
        }

        @JavascriptInterface
        public void cancelListening() {
            if (onApp()) main.post(() -> MainActivity.this.cancelListening(false));
        }

        @JavascriptInterface
        public void record() {
            if (onApp()) main.post(MainActivity.this::record);
        }

        @JavascriptInterface
        public void stopRecording() {
            recStop = true;
        }

        @JavascriptInterface
        public void cancelRecording() {
            recSession++;
            recStop = true;
        }

        /** The phone link (notifications, battery, ringer, replies from the PC). */
        @JavascriptInterface
        public String linkState() {
            if (!onApp()) return "{}";
            try {
                return new JSONObject().put("enabled", PhoneLink.enabled(MainActivity.this))
                        .put("connected", PhoneLink.connected).put("pc", PhoneLink.pcOnline)
                        .put("calls", checkSelfPermission(Manifest.permission.ANSWER_PHONE_CALLS) == PackageManager.PERMISSION_GRANTED).toString();
            } catch (Exception e) {
                return "{}";
            }
        }

        @JavascriptInterface
        public void openLinkSettings() {
            if (onApp()) main.post(() -> {
                if (PhoneLink.enabled(MainActivity.this)
                        && checkSelfPermission(Manifest.permission.ANSWER_PHONE_CALLS) != PackageManager.PERMISSION_GRANTED) {
                    askCallPermission();
                    return;
                }
                pendingCallAsk = true;
                try { startActivity(PhoneLink.settingsIntent(MainActivity.this)); }
                catch (Exception e) { Toast.makeText(MainActivity.this, "Open Settings > Notifications > Notification access", Toast.LENGTH_LONG).show(); }
            });
        }

        @JavascriptInterface
        public void notify(String title, String text) {
            if (onApp() && !resumed) MainActivity.this.notify(CH_ALERTS, title, text);
        }

        @JavascriptInterface
        public void unpair() {
            if (!onApp()) return;
            Pairing.clear(MainActivity.this);
            main.post(() -> loadSetup(""));
        }

        @JavascriptInterface
        public void checkAppUpdate() {
            if (onApp()) Updater.check(MainActivity.this);
        }
    }
}
