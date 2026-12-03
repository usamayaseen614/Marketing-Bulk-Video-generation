import android.app.Instrumentation;
import android.os.Looper;
import android.os.SystemClock;
import android.view.KeyEvent;

public final class SelectAll {
    public static void main(String[] args) {
        Looper.prepare();
        Instrumentation input = new Instrumentation();
        long now = SystemClock.uptimeMillis();
        int ctrl = KeyEvent.META_CTRL_ON | KeyEvent.META_CTRL_LEFT_ON;
        for (int action : new int[]{KeyEvent.ACTION_DOWN, KeyEvent.ACTION_UP}) {
            input.sendKeySync(new KeyEvent(now, now, action, KeyEvent.KEYCODE_A, 0, ctrl));
        }
    }
}
