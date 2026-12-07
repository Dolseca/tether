package app.tether.phone;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.RemoteInput;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.media.AudioAttributes;
import android.media.AudioManager;
import android.media.Ringtone;
import android.media.RingtoneManager;
import android.net.Uri;
import android.os.BatteryManager;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.service.notification.NotificationListenerService;
import android.service.notification.StatusBarNotification;
import android.telecom.TelecomManager;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * The phone link: once you allow it (Android's "Notification access"), the phone and the PC stay connected
 * even when the Tether app is closed. It sends the phone's notifications, battery and ringer to the PC, and
 * keeps one request open to the PC for things to do: reply to a message, silent / vibrate, Do Not Disturb,
 * dismiss a notification, open a link, ring to find the phone.
 * Only the apps you pick (Settings > Phone link; messaging apps until you pick) and calls are sent, and
 * everything goes only to your own PC (the paired address); nothing is stored on the phone.
 */
public class PhoneLink extends NotificationListenerService {
    static volatile boolean connected;     // the listener is bound (access is on)
    static volatile boolean pcOnline;      // the PC answered the last poll
    private static final String CH_LINK = "link";

    private final Map<String, Notification.Action> replies = new ConcurrentHashMap<>();
    private final Map<String, Notification.Action[]> calls = new ConcurrentHashMap<>();   // ringing call -> {decline, answer}
    private static final Pattern MESSAGING = Pattern.compile(
            "whatsapp|telegram|messag|messenger|signal|sms|mms|discord|instagram|snapchat|viber|slack|teams|mms|org\\.thoughtcrime");
    private static final Pattern DECLINE = Pattern.compile("(?i)decline|reject|dismiss|hang ?up|end call|رفض|إنهاء|انهاء|إلغاء");
    private static final Pattern ANSWER = Pattern.compile("(?i)answer|accept|رد|قبول|إجابة|اجابة");
    private volatile Set<String> allowed;          // null: messaging apps (you haven't picked yet)
    private final ExecutorService sendPool = Executors.newSingleThreadExecutor();
    private final Handler main = new Handler(Looper.getMainLooper());
    private volatile boolean running;
    private Thread poller;
    private Ringtone ringing;
    private int ids = 500;

    static boolean enabled(Context c) {
        String flat = Settings.Secure.getString(c.getContentResolver(), "enabled_notification_listeners");
        return flat != null && flat.contains(new ComponentName(c, PhoneLink.class).flattenToString());
    }

    static Intent settingsIntent(Context c) {
        Intent i = new Intent(Settings.ACTION_NOTIFICATION_LISTENER_DETAIL_SETTINGS);
        i.putExtra(Settings.EXTRA_NOTIFICATION_LISTENER_COMPONENT_NAME, new ComponentName(c, PhoneLink.class).flattenToString());
        if (i.resolveActivity(c.getPackageManager()) == null) i = new Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS);
        return i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
    }

    // ------------------------------------------------------------------ lifecycle
    @Override
    public void onListenerConnected() {
        connected = true;
        running = true;
        getSystemService(NotificationManager.class).createNotificationChannel(
                new NotificationChannel(CH_LINK, "From your PC", NotificationManager.IMPORTANCE_HIGH));
        String saved = prefs().getString("apps", null);
        if (saved != null) allowed = toSet(saved);
        sendExisting();
        sendAppList();
        poller = new Thread(this::pollLoop, "tether-link");
        poller.start();
    }

    @Override
    public void onListenerDisconnected() {
        connected = false;
        running = false;
        pcOnline = false;
        if (poller != null) poller.interrupt();
    }

    @Override
    public void onDestroy() {
        running = false;
        connected = false;
        if (poller != null) poller.interrupt();
        sendPool.shutdownNow();
        super.onDestroy();
    }

    // ------------------------------------------------------------------ notifications -> PC
    @Override
    public void onNotificationPosted(StatusBarNotification sbn) {
        JSONObject n = describe(sbn);
        if (n != null) post("/api/phone/notif", n);
    }

    @Override
    public void onNotificationRemoved(StatusBarNotification sbn) {
        replies.remove(sbn.getKey());
        calls.remove(sbn.getKey());
        if (skip(sbn) || !wanted(sbn)) return;
        try {
            post("/api/phone/notif", new JSONObject().put("key", sbn.getKey()).put("removed", true));
        } catch (Exception ignored) {
            // nothing to send
        }
    }

    private void sendExisting() {
        try {
            StatusBarNotification[] all = getActiveNotifications();
            JSONArray items = new JSONArray();
            if (all != null) for (StatusBarNotification s : all) {
                JSONObject n = describe(s);
                if (n != null) items.put(n);
            }
            post("/api/phone/notif", new JSONObject().put("items", items).put("initial", true));
        } catch (Exception ignored) {
            // the PC gets them as they come
        }
    }

    private boolean skip(StatusBarNotification sbn) {
        Notification n = sbn.getNotification();
        if (getPackageName().equals(sbn.getPackageName())) return true;
        if ((n.flags & Notification.FLAG_GROUP_SUMMARY) != 0) return true;
        boolean call = Notification.CATEGORY_CALL.equals(n.category) || Notification.CATEGORY_MISSED_CALL.equals(n.category);
        return !call && (n.flags & (Notification.FLAG_ONGOING_EVENT | Notification.FLAG_FOREGROUND_SERVICE)) != 0;
    }

    private static boolean isCall(Notification n) {
        return Notification.CATEGORY_CALL.equals(n.category) || Notification.CATEGORY_MISSED_CALL.equals(n.category);
    }

    /** Only the apps you picked go to the PC (and calls, which the PC can turn off itself). */
    private boolean wanted(StatusBarNotification sbn) {
        if (isCall(sbn.getNotification())) return true;
        Set<String> a = allowed;
        String pkg = sbn.getPackageName();
        return a == null ? MESSAGING.matcher(pkg).find() : a.contains(pkg);
    }

    private SharedPreferences prefs() {
        return getSharedPreferences("link", MODE_PRIVATE);
    }

    private static Set<String> toSet(String csv) {
        Set<String> out = new HashSet<>();
        for (String p : csv.split(",")) if (!p.trim().isEmpty()) out.add(p.trim());
        return out;
    }

    private JSONObject describe(StatusBarNotification sbn) {
        if (skip(sbn) || !wanted(sbn)) return null;
        Notification n = sbn.getNotification();
        Bundle x = n.extras;
        CharSequence title = x.getCharSequence(Notification.EXTRA_TITLE);
        CharSequence text = x.getCharSequence(Notification.EXTRA_BIG_TEXT);
        if (text == null) text = x.getCharSequence(Notification.EXTRA_TEXT);
        if ((title == null || title.length() == 0) && (text == null || text.length() == 0)) return null;
        Notification.Action reply = null;
        if (n.actions != null) for (Notification.Action a : n.actions) {
            if (a.getRemoteInputs() != null && a.getRemoteInputs().length > 0) { reply = a; break; }
        }
        if (reply != null) replies.put(sbn.getKey(), reply);
        boolean ringingCall = false;
        if (Notification.CATEGORY_CALL.equals(n.category)) {
            Notification.Action decline = null, answer = null;
            if (n.actions != null) for (Notification.Action a : n.actions) {
                String t = a.title == null ? "" : a.title.toString();
                if (decline == null && DECLINE.matcher(t).find()) decline = a;
                else if (answer == null && ANSWER.matcher(t).find()) answer = a;
            }
            calls.put(sbn.getKey(), new Notification.Action[] {decline, answer});
            ringingCall = answer != null;   // an ongoing call has "Hang up" but no "Answer"
        }
        try {
            return new JSONObject().put("key", sbn.getKey()).put("pkg", sbn.getPackageName()).put("app", appName(sbn.getPackageName()))
                    .put("title", title == null ? "" : title.toString()).put("text", text == null ? "" : text.toString())
                    .put("reply", reply != null).put("t", sbn.getPostTime() / 1000.0)
                    .put("call", isCall(n) ? (ringingCall ? "ringing" : Notification.CATEGORY_MISSED_CALL.equals(n.category) ? "missed" : "active") : "");
        } catch (Exception e) {
            return null;
        }
    }

    /** The apps on the phone (with a home-screen icon), so you can pick which ones the PC hears about. */
    private void sendAppList() {
        try {
            PackageManager pm = getPackageManager();
            Intent launcher = new Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER);
            List<ResolveInfo> found = pm.queryIntentActivities(launcher, 0);
            JSONArray apps = new JSONArray();
            Set<String> seen = new HashSet<>();
            for (ResolveInfo ri : found) {
                String pkg = ri.activityInfo.packageName;
                if (pkg.equals(getPackageName()) || !seen.add(pkg)) continue;
                apps.put(new JSONObject().put("pkg", pkg).put("app", ri.loadLabel(pm).toString()));
            }
            post("/api/phone/apps", new JSONObject().put("apps", apps));
        } catch (Exception ignored) {
            // the PC lists the apps it has seen instead
        }
    }

    /** The PC sent the apps you picked: remember them, and send what's already there from newly picked apps. */
    private void setAllowed(JSONArray list) {
        if (list == null) return;
        Set<String> a = new HashSet<>();
        for (int i = 0; i < list.length(); i++) if (!list.optString(i).isEmpty()) a.add(list.optString(i));
        if (a.equals(allowed)) return;
        allowed = a;
        prefs().edit().putString("apps", String.join(",", a)).apply();
        sendExisting();
    }

    private String appName(String pkg) {
        try {
            PackageManager pm = getPackageManager();
            ApplicationInfo ai = pm.getApplicationInfo(pkg, 0);
            return pm.getApplicationLabel(ai).toString();
        } catch (Exception e) {
            return pkg;
        }
    }

    // ------------------------------------------------------------------ talking to the PC
    private void post(String path, JSONObject body) {
        if (sendPool.isShutdown()) return;
        sendPool.execute(() -> {
            Pairing p = Pairing.load(this);
            if (!p.ok()) return;
            for (String base : new String[] {p.base, p.pub}) {
                if (base.isEmpty()) continue;
                try {
                    if (Net.postJson(base + path, p.token, body, 5000).status < 500) return;
                } catch (Exception ignored) {
                    // try the other address
                }
            }
        });
    }

    private String statusQuery() {
        Intent b = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        int level = b == null ? -1 : b.getIntExtra(BatteryManager.EXTRA_LEVEL, -1);
        int scale = b == null ? 100 : b.getIntExtra(BatteryManager.EXTRA_SCALE, 100);
        boolean plugged = b != null && b.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) != 0;
        AudioManager am = getSystemService(AudioManager.class);
        int rm = am.getRingerMode();
        String ringer = rm == AudioManager.RINGER_MODE_SILENT ? "silent" : rm == AudioManager.RINGER_MODE_VIBRATE ? "vibrate" : "normal";
        int filter = getCurrentInterruptionFilter();
        boolean dnd = filter != INTERRUPTION_FILTER_ALL && filter != INTERRUPTION_FILTER_UNKNOWN;
        return "?battery=" + (level < 0 ? "" : String.valueOf(Math.round(level * 100f / Math.max(1, scale))))
                + "&charging=" + (plugged ? "1" : "0") + "&ringer=" + ringer + "&dnd=" + (dnd ? "1" : "0");
    }

    private void pollLoop() {
        int wait = 3000;
        String base = "";
        while (running) {
            Pairing p = Pairing.load(this);
            if (!p.ok()) { sleep(30000); continue; }
            try {
                if (base.isEmpty()) base = p.reachable();
                if (base.isEmpty()) throw new IllegalStateException("PC not reachable");
                // the PC holds this request up to 50 s: one quick wake-up a minute keeps the battery happy
                Net.Resp r = Net.get(base + "/api/phone/wait" + statusQuery(), p.token, 6000, 65000);
                if (r.status == 401) { sleep(60000); continue; }
                if (r.status != 200) throw new IllegalStateException("HTTP " + r.status);
                pcOnline = true;
                wait = 3000;
                JSONObject body = r.json();
                if (body.has("apps") && !body.isNull("apps")) setAllowed(body.optJSONArray("apps"));
                JSONArray cmds = body.optJSONArray("cmds");
                if (cmds != null) for (int i = 0; i < cmds.length(); i++) run(cmds.optJSONObject(i));
            } catch (Exception e) {
                pcOnline = false;
                base = "";
                sleep(wait);
                wait = Math.min(wait * 2, 60000);   // the PC is off or away: check less and less often
            }
        }
    }

    private void sleep(long ms) {
        try { Thread.sleep(ms); } catch (InterruptedException e) { Thread.currentThread().interrupt(); }
    }

    // ------------------------------------------------------------------ commands from the PC
    private void run(JSONObject c) {
        if (c == null) return;
        String op = c.optString("op");
        try {
            switch (op) {
                case "reply": reply(c.optString("key"), c.optString("text")); break;
                case "ringer": ringer(c.optString("mode")); break;
                case "dnd": requestInterruptionFilter(c.optBoolean("on") ? INTERRUPTION_FILTER_PRIORITY : INTERRUPTION_FILTER_ALL); break;
                case "dismiss": cancelNotification(c.optString("key")); break;
                case "open": openLink(c.optString("url")); break;
                case "ring": main.post(this::ring); break;
                case "stop_ring": main.post(this::stopRing); break;
                case "call": call(c.optString("action")); break;
                case "apps": sendAppList(); break;
                default: break;
            }
        } catch (Exception e) {
            android.util.Log.w("Tether", "link command " + op + ": " + e);
        }
        post("/api/phone/status", statusJson());
    }

    private JSONObject statusJson() {
        JSONObject o = new JSONObject();
        try {
            for (String kv : statusQuery().substring(1).split("&")) {
                String[] p = kv.split("=", 2);
                if (p.length < 2 || p[1].isEmpty()) continue;
                if (p[0].equals("battery")) o.put("battery", Integer.parseInt(p[1]));
                else if (p[0].equals("charging") || p[0].equals("dnd")) o.put(p[0], p[1].equals("1"));
                else o.put(p[0], p[1]);
            }
        } catch (Exception ignored) {
            // send what we have
        }
        return o;
    }

    private void reply(String key, String text) throws Exception {
        Notification.Action a = replies.get(key);
        if (a == null || text.isEmpty()) return;
        Intent fill = new Intent();
        Bundle results = new Bundle();
        for (RemoteInput ri : a.getRemoteInputs()) results.putCharSequence(ri.getResultKey(), text);
        RemoteInput.addResultsToIntent(a.getRemoteInputs(), fill, results);
        a.actionIntent.send(this, 0, fill);
    }

    /** Decline (or end) or answer the call that's ringing: with the call's own button, else through Android. */
    @SuppressWarnings("deprecation")
    private void call(String action) throws Exception {
        boolean answer = "answer".equals(action);
        for (Notification.Action[] a : calls.values()) {
            Notification.Action btn = answer ? a[1] : a[0];
            if (btn != null) { btn.actionIntent.send(); return; }
        }
        TelecomManager tm = getSystemService(TelecomManager.class);
        if (checkSelfPermission(android.Manifest.permission.ANSWER_PHONE_CALLS) != PackageManager.PERMISSION_GRANTED) return;
        if (answer) tm.acceptRingingCall(); else tm.endCall();
    }

    private void ringer(String mode) {
        AudioManager am = getSystemService(AudioManager.class);
        int want = "silent".equals(mode) ? AudioManager.RINGER_MODE_SILENT
                : "vibrate".equals(mode) ? AudioManager.RINGER_MODE_VIBRATE : AudioManager.RINGER_MODE_NORMAL;
        try {
            am.setRingerMode(want);
        } catch (SecurityException e) {
            // silent needs Do Not Disturb access: vibrate is the closest the phone allows without it
            if (want == AudioManager.RINGER_MODE_SILENT) am.setRingerMode(AudioManager.RINGER_MODE_VIBRATE);
        }
    }

    private void openLink(String url) {
        if (!url.startsWith("http://") && !url.startsWith("https://")) return;
        Intent view = new Intent(Intent.ACTION_VIEW, Uri.parse(url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        PendingIntent pi = PendingIntent.getActivity(this, ids, view, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Notification n = new Notification.Builder(this, CH_LINK).setSmallIcon(R.drawable.ic_stat).setColor(0xFFFF6B2B)
                .setContentTitle("Link from your PC").setContentText(url).setContentIntent(pi).setAutoCancel(true).build();
        try {
            getSystemService(NotificationManager.class).notify(ids++, n);
        } catch (SecurityException ignored) {
            // notifications are off for Tether
        }
    }

    private void ring() {
        stopRing();
        Uri u = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_ALARM);
        if (u == null) u = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE);
        ringing = RingtoneManager.getRingtone(this, u);
        if (ringing == null) return;
        ringing.setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ALARM).build());
        AudioManager am = getSystemService(AudioManager.class);
        am.setStreamVolume(AudioManager.STREAM_ALARM, am.getStreamMaxVolume(AudioManager.STREAM_ALARM), 0);
        ringing.play();
        main.postDelayed(this::stopRing, 30000);
    }

    private void stopRing() {
        if (ringing != null) { ringing.stop(); ringing = null; }
    }
}
