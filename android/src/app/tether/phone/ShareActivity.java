package app.tether.phone;

import android.app.Activity;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.widget.Toast;

import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

/**
 * "Share > Send to PC" from any app. Text and links land on the PC clipboard, a single photo lands on the PC
 * clipboard as an image, anything else (or several things) is saved in the PC's receive folder.
 */
public class ShareActivity extends Activity {
    @Override
    @SuppressWarnings("deprecation")
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        Intent in = getIntent();
        Pairing p = Pairing.load(this);
        if (!p.ok()) {
            Toast.makeText(this, "Open Tether and pair it with your PC first", Toast.LENGTH_LONG).show();
            startActivity(new Intent(this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            finish();
            return;
        }
        List<Uri> uris = new ArrayList<>();
        if (Intent.ACTION_SEND_MULTIPLE.equals(in.getAction())) {
            ArrayList<Uri> list = in.getParcelableArrayListExtra(Intent.EXTRA_STREAM);
            if (list != null) uris.addAll(list);
        } else {
            Uri u = in.getParcelableExtra(Intent.EXTRA_STREAM);
            if (u != null) uris.add(u);
        }
        CharSequence textCs = in.getCharSequenceExtra(Intent.EXTRA_TEXT);
        String text = textCs == null ? "" : textCs.toString();
        String type = in.getType() == null ? "" : in.getType();
        Toast.makeText(this, "Sending to your PC…", Toast.LENGTH_SHORT).show();

        new Thread(() -> {
            String msg;
            try {
                String base = p.reachable();
                if (base.isEmpty()) throw new IllegalStateException("can't reach your PC. Is Tether running?");
                Net.Resp r;
                if (uris.isEmpty()) {
                    if (text.isEmpty()) throw new IllegalStateException("nothing to send");
                    r = Net.postJson(base + "/api/clip", p.token, new JSONObject().put("text", text), 10000);
                    msg = "On your PC's clipboard";
                } else if (uris.size() == 1 && type.startsWith("image/")) {
                    r = Net.postFiles(this, base + "/api/clip", p.token, uris);
                    msg = "Photo on your PC's clipboard";
                } else {
                    r = Net.postFiles(this, base + "/api/files", p.token, uris);
                    msg = uris.size() == 1 ? "Saved on your PC" : uris.size() + " files saved on your PC";
                }
                if (r.status != 200) throw new IllegalStateException(r.json().optString("error", "the PC said " + r.status));
            } catch (Exception e) {
                msg = "Couldn't send: " + e.getMessage();
            }
            final String m = msg;
            runOnUiThread(() -> {
                Toast.makeText(getApplicationContext(), m, Toast.LENGTH_LONG).show();
                finish();
            });
        }, "tether-share").start();
    }
}
