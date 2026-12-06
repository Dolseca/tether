package app.tether.phone;

import android.content.Context;
import android.content.SharedPreferences;

/** Which PC this phone is paired with: its address on the Wi-Fi, an optional "anywhere" address, the token. */
final class Pairing {
    private static final String PREFS = "pairing";

    final String base;     // http://192.168.1.20:8765
    final String pub;      // https://my-pc.tailnet.ts.net (optional)
    final String token;
    final String host;     // the PC's name, used to find it again if its address changes

    Pairing(String base, String pub, String token, String host) {
        this.base = base == null ? "" : base;
        this.pub = pub == null ? "" : pub;
        this.token = token == null ? "" : token;
        this.host = host == null ? "" : host;
    }

    boolean ok() {
        return !base.isEmpty() && !token.isEmpty();
    }

    static Pairing load(Context c) {
        SharedPreferences p = c.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        return new Pairing(p.getString("base", ""), p.getString("pub", ""), p.getString("token", ""), p.getString("host", ""));
    }

    void save(Context c) {
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
                .putString("base", base).putString("pub", pub).putString("token", token).putString("host", host).apply();
    }

    Pairing withBase(String b) {
        return new Pairing(b, pub, token, host);
    }

    static void clear(Context c) {
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().clear().apply();
    }

    /** The address that answers right now (Wi-Fi first, then the "anywhere" one), or "" if neither. */
    String reachable() {
        if (Net.tokenWorks(base, token)) return base;
        if (!pub.isEmpty() && Net.tokenWorks(pub, token)) return pub;
        return "";
    }
}
