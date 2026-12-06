package app.tether.phone;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInstaller;

/** Hears back from Android about an update install. */
public class UpdateReceiver extends BroadcastReceiver {
    static final String ACTION = "app.tether.phone.UPDATE_RESULT";

    @Override
    @SuppressWarnings("deprecation")
    public void onReceive(Context c, Intent intent) {
        int status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
        if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
            // Android wants the user to confirm: show its own "Update this app?" screen.
            Intent confirm = intent.getParcelableExtra(Intent.EXTRA_INTENT);
            try {
                if (confirm == null) throw new IllegalStateException("no confirm screen");
                c.startActivity(confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            } catch (Exception e) {
                Updater.set(c, "available");
            }
        } else if (status == PackageInstaller.STATUS_SUCCESS) {
            Updater.set(c, "current");
        } else if (status == PackageInstaller.STATUS_FAILURE_ABORTED) {
            Updater.set(c, "available"); // the user said no for now
        } else {
            Updater.set(c, "failed");
        }
    }
}
