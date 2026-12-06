package app.tether.phone;

import android.content.ContentResolver;
import android.content.Context;
import android.database.Cursor;
import android.net.ConnectivityManager;
import android.net.LinkAddress;
import android.net.LinkProperties;
import android.net.Network;
import android.net.Uri;
import android.provider.OpenableColumns;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

/** Small HTTP helpers for talking to the Tether server on the PC. */
final class Net {
    static final int DEFAULT_PORT = 8765;

    private Net() {}

    static final class Resp {
        final int status;
        final String body;
        Resp(int status, String body) { this.status = status; this.body = body; }
        JSONObject json() {
            try { return new JSONObject(body); } catch (Exception e) { return new JSONObject(); }
        }
    }

    static HttpURLConnection open(String url, int timeoutMs) throws Exception {
        HttpURLConnection con = (HttpURLConnection) new URL(url).openConnection();
        con.setConnectTimeout(timeoutMs);
        con.setReadTimeout(Math.max(timeoutMs, 15000));
        con.setUseCaches(false);
        con.setRequestProperty("User-Agent", "Tether-Android");
        return con;
    }

    static String read(InputStream in, int max) throws Exception {
        if (in == null) return "";
        try (InputStream s = in) {
            ByteArrayOutputStream buf = new ByteArrayOutputStream();
            byte[] chunk = new byte[8192];
            int n;
            while ((n = s.read(chunk)) > 0) {
                buf.write(chunk, 0, n);
                if (buf.size() > max) throw new IllegalStateException("answer too big");
            }
            return new String(buf.toByteArray(), StandardCharsets.UTF_8);
        }
    }

    static Resp get(String url, String token, int timeoutMs) throws Exception {
        return get(url, token, timeoutMs, Math.max(timeoutMs, 15000));
    }

    static Resp get(String url, String token, int timeoutMs, int readMs) throws Exception {
        HttpURLConnection con = open(url, timeoutMs);
        con.setReadTimeout(readMs);
        try {
            if (token != null) con.setRequestProperty("X-Tether-Token", token);
            int st = con.getResponseCode();
            return new Resp(st, read(st < 400 ? con.getInputStream() : con.getErrorStream(), 4 << 20));
        } finally {
            con.disconnect();
        }
    }

    static Resp postJson(String url, String token, JSONObject body, int timeoutMs) throws Exception {
        HttpURLConnection con = open(url, timeoutMs);
        try {
            con.setRequestMethod("POST");
            con.setDoOutput(true);
            con.setRequestProperty("Content-Type", "application/json");
            if (token != null) con.setRequestProperty("X-Tether-Token", token);
            byte[] data = body.toString().getBytes(StandardCharsets.UTF_8);
            con.setFixedLengthStreamingMode(data.length);
            try (OutputStream out = con.getOutputStream()) { out.write(data); }
            int st = con.getResponseCode();
            return new Resp(st, read(st < 400 ? con.getInputStream() : con.getErrorStream(), 1 << 20));
        } finally {
            con.disconnect();
        }
    }

    /** Streams files from content:// URIs to the PC as multipart/form-data, field "file". */
    static Resp postFiles(Context c, String url, String token, List<Uri> uris) throws Exception {
        String boundary = "----tether" + System.nanoTime();
        HttpURLConnection con = open(url, 10000);
        con.setReadTimeout(120000);
        try {
            con.setRequestMethod("POST");
            con.setDoOutput(true);
            con.setChunkedStreamingMode(64 * 1024);
            con.setRequestProperty("Content-Type", "multipart/form-data; boundary=" + boundary);
            con.setRequestProperty("X-Tether-Token", token);
            ContentResolver cr = c.getContentResolver();
            try (OutputStream out = con.getOutputStream()) {
                for (Uri u : uris) {
                    String name = displayName(c, u).replace("\"", "_").replace("\r", "").replace("\n", "");
                    String type = cr.getType(u);
                    if (type == null) type = "application/octet-stream";
                    out.write(("--" + boundary + "\r\nContent-Disposition: form-data; name=\"file\"; filename=\"" + name
                            + "\"\r\nContent-Type: " + type + "\r\n\r\n").getBytes(StandardCharsets.UTF_8));
                    try (InputStream in = cr.openInputStream(u)) {
                        if (in == null) throw new IllegalStateException("can't open " + name);
                        byte[] chunk = new byte[64 * 1024];
                        int n;
                        while ((n = in.read(chunk)) > 0) out.write(chunk, 0, n);
                    }
                    out.write("\r\n".getBytes(StandardCharsets.UTF_8));
                }
                out.write(("--" + boundary + "--\r\n").getBytes(StandardCharsets.UTF_8));
            }
            int st = con.getResponseCode();
            return new Resp(st, read(st < 400 ? con.getInputStream() : con.getErrorStream(), 1 << 20));
        } finally {
            con.disconnect();
        }
    }

    static String displayName(Context c, Uri u) {
        try (Cursor cur = c.getContentResolver().query(u, new String[] {OpenableColumns.DISPLAY_NAME}, null, null, null)) {
            if (cur != null && cur.moveToFirst()) {
                String n = cur.getString(0);
                if (n != null && !n.isEmpty()) return n;
            }
        } catch (Exception ignored) {
            // fall back to the last path segment
        }
        String last = u.getLastPathSegment();
        return last == null || last.isEmpty() ? "file" : last;
    }

    /** "192.168.1.5", "192.168.1.5:9000", "http://host:port/..." -> "http://host:port" */
    static String normalize(String input) {
        String s = input == null ? "" : input.trim();
        if (s.isEmpty()) return "";
        if (!s.startsWith("http://") && !s.startsWith("https://")) s = "http://" + s;
        try {
            Uri u = Uri.parse(s);
            if (u.getHost() == null || u.getHost().isEmpty()) return "";
            int port = u.getPort();
            if (port < 0 && "http".equals(u.getScheme())) port = DEFAULT_PORT;
            String host = u.getHost().contains(":") ? "[" + u.getHost() + "]" : u.getHost();
            return u.getScheme() + "://" + host + (port > 0 ? ":" + port : "");
        } catch (Exception e) {
            return "";
        }
    }

    /** Is there a Tether server at base? Returns its /api/hello answer, or null. */
    static JSONObject hello(String base, int timeoutMs) {
        try {
            Resp r = get(base + "/api/hello", null, timeoutMs, timeoutMs + 1500);
            if (r.status != 200) return null;
            JSONObject j = r.json();
            return "tether".equals(j.optString("app")) ? j : null;
        } catch (Exception e) {
            return null;
        }
    }

    /** Does this token open the PC at base? */
    static boolean tokenWorks(String base, String token) {
        try {
            return get(base + "/api/state", token, 4000).status == 200;
        } catch (Exception e) {
            return false;
        }
    }

    interface Found { void found(String base, JSONObject hello); }

    /** Asks every address on this Wi-Fi (a /24) whether it runs Tether. Blocks until done (about 3 s). */
    static void scan(Context c, int port, Found cb) {
        List<String> prefixes = new ArrayList<>();
        String own = "";
        try {
            ConnectivityManager cm = c.getSystemService(ConnectivityManager.class);
            Network n = cm.getActiveNetwork();
            LinkProperties lp = n == null ? null : cm.getLinkProperties(n);
            if (lp != null) {
                for (LinkAddress la : lp.getLinkAddresses()) {
                    InetAddress a = la.getAddress();
                    if (a instanceof Inet4Address && !a.isLoopbackAddress()) {
                        own = a.getHostAddress();
                        prefixes.add(own.substring(0, own.lastIndexOf('.') + 1));
                    }
                }
            }
        } catch (Exception ignored) {
            // no network info: nothing to scan
        }
        ExecutorService pool = Executors.newFixedThreadPool(48);
        for (String prefix : prefixes) {
            for (int i = 1; i < 255; i++) {
                final String ip = prefix + i;
                if (ip.equals(own)) continue;
                pool.execute(() -> {
                    String base = "http://" + ip + ":" + port;
                    JSONObject h = hello(base, 700);
                    if (h != null) cb.found(base, h);
                });
            }
        }
        pool.shutdown();
        try {
            pool.awaitTermination(15, TimeUnit.SECONDS);
        } catch (InterruptedException ignored) {
            Thread.currentThread().interrupt();
        }
    }
}
