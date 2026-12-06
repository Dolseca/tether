package app.tether.phone;

import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInstaller;
import android.os.Build;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;

/**
 * Self-update from the GitHub releases of Tether. Release "v3.1.2" carries version code 30102 and a
 * Tether.apk file. Android refuses any update not signed with this app's own key, so a tampered download
 * cannot install.
 */
final class Updater {
    private static final String API = "https://api.github.com/repos/";
    private static final long AUTO_GAP_MS = 6L * 3600_000L;
    private static final long MAX_APK_BYTES = 60L * 1024 * 1024;
    private static final String PREFS = "updater";

    /** idle, checking, current, available, downloading, installing, failed */
    static volatile String state = "idle";
    static volatile String latest = "";
    private static boolean busy;

    private Updater() {}

    static String repo(Context c) {
        return c.getString(R.string.update_repo).trim();
    }

    static boolean enabled(Context c) {
        return repo(c).matches("[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+");
    }

    static long currentCode(Context c) {
        try {
            return c.getPackageManager().getPackageInfo(c.getPackageName(), 0).getLongVersionCode();
        } catch (Exception e) {
            return 0;
        }
    }

    static void set(Context c, String s) {
        state = s;
        MainActivity.notifyUpdateState();
    }

    /** When the app opens: at most one check every few hours, and it installs what it finds. */
    static void auto(Context c) {
        if (!enabled(c)) return;
        long last = c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getLong("last", 0);
        if (Math.abs(System.currentTimeMillis() - last) < AUTO_GAP_MS) return;
        run(c);
    }

    /** "Check for an app update" in Settings. */
    static void check(Context c) {
        if (enabled(c)) run(c);
    }

    /** "v3.1.2" -> 30102. Anything odd -> 0 (never newer). */
    static long parseCode(String tag) {
        String[] parts = tag.replaceAll("^[^0-9]+", "").split("[^0-9]+");
        long code = 0;
        for (int i = 0; i < 3; i++) {
            long n = 0;
            if (i < parts.length && !parts[i].isEmpty()) {
                if (parts[i].length() > 4) return 0;
                n = Long.parseLong(parts[i]);
            }
            if (i > 0 && n > 99) return 0;
            code = code * 100 + n;
        }
        return code;
    }

    private static void run(Context ctx) {
        final Context c = ctx.getApplicationContext();
        synchronized (Updater.class) {
            if (busy) return;
            busy = true;
        }
        set(c, "checking");
        new Thread(() -> {
            try {
                HttpURLConnection con = open(API + repo(c) + "/releases/latest");
                String body;
                try {
                    int st = con.getResponseCode();
                    if (st == 404) body = null;  // no release yet
                    else if (st != 200) throw new IllegalStateException("HTTP " + st);
                    else body = Net.read(con.getInputStream(), 2 << 20);
                } finally {
                    con.disconnect();
                }
                c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putLong("last", System.currentTimeMillis()).apply();
                if (body == null) { set(c, "current"); return; }
                JSONObject rel = new JSONObject(body);
                String tag = rel.optString("tag_name", "");
                long code = parseCode(tag);
                String url = "";
                JSONArray assets = rel.optJSONArray("assets");
                if (assets != null) {
                    for (int i = 0; i < assets.length(); i++) {
                        JSONObject a = assets.optJSONObject(i);
                        if (a != null && a.optString("name", "").toLowerCase().endsWith(".apk")) {
                            url = a.optString("browser_download_url", "");
                            break;
                        }
                    }
                }
                String prefix = "https://github.com/" + repo(c) + "/releases/download/";
                if (code <= currentCode(c) || !url.startsWith(prefix)) {
                    latest = "";
                    set(c, "current");
                    return;
                }
                latest = tag.replaceAll("^[vV]", "");
                set(c, "downloading");
                downloadAndInstall(c, url);
            } catch (Exception e) {
                set(c, "failed");
            } finally {
                synchronized (Updater.class) {
                    busy = false;
                }
            }
        }, "tether-updater").start();
    }

    private static HttpURLConnection open(String url) throws Exception {
        HttpURLConnection con = Net.open(url, 15000);
        con.setReadTimeout(30000);
        con.setInstanceFollowRedirects(true);
        con.setRequestProperty("User-Agent", "tether-updater");
        con.setRequestProperty("Accept", "application/vnd.github+json, application/octet-stream");
        return con;
    }

    private static void downloadAndInstall(Context c, String url) throws Exception {
        PackageInstaller installer = c.getPackageManager().getPackageInstaller();
        PackageInstaller.SessionParams params = new PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL);
        params.setAppPackageName(c.getPackageName());
        if (Build.VERSION.SDK_INT >= 31) {
            // An app updating itself may skip the confirm screen; Android falls back to asking when it must.
            params.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED);
        }
        int id = installer.createSession(params);
        boolean committed = false;
        PackageInstaller.Session session = installer.openSession(id);
        HttpURLConnection con = open(url);
        try {
            if (con.getResponseCode() != 200) throw new IllegalStateException("HTTP " + con.getResponseCode());
            long size = con.getContentLengthLong();
            if (size > MAX_APK_BYTES) throw new IllegalStateException("too big");
            try (InputStream in = con.getInputStream();
                 OutputStream out = session.openWrite("tether.apk", 0, size > 0 ? size : -1)) {
                byte[] chunk = new byte[65536];
                long total = 0;
                int n;
                while ((n = in.read(chunk)) > 0) {
                    out.write(chunk, 0, n);
                    total += n;
                    if (total > MAX_APK_BYTES) throw new IllegalStateException("too big");
                }
                session.fsync(out);
            }
            set(c, "installing");
            Intent result = new Intent(c, UpdateReceiver.class).setAction(UpdateReceiver.ACTION);
            PendingIntent pi = PendingIntent.getBroadcast(c, 77, result, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_MUTABLE);
            session.commit(pi.getIntentSender());
            committed = true;
        } finally {
            con.disconnect();
            session.close();
            if (!committed) {
                try {
                    installer.abandonSession(id);
                } catch (Exception ignored) {
                    // the session is already gone
                }
            }
        }
    }
}
