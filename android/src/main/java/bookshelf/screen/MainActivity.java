package bookshelf.screen;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.os.Build;
import android.os.Bundle;
import android.text.InputType;
import android.text.TextUtils;
import android.view.View;
import android.view.WindowManager;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;

/** Shows the server's /screen page over the whole screen, and keeps the screen on. */
public class MainActivity extends Activity {
    private WebView web;
    private SharedPreferences saved;
    private final Runnable open = () -> web.loadUrl(saved.getString("server", "") + "/screen");

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        saved = getPreferences(MODE_PRIVATE);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        if (Build.VERSION.SDK_INT >= 28) { // use the space around the camera too
            WindowManager.LayoutParams layout = getWindow().getAttributes();
            layout.layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES;
            getWindow().setAttributes(layout);
        }
        web = new WebView(this);
        web.setBackgroundColor(Color.WHITE);
        web.getSettings().setJavaScriptEnabled(true);
        web.getSettings().setDomStorageEnabled(true); // the page keeps its screen ID there
        web.setWebViewClient(new WebViewClient() {
            @Override
            public void onReceivedError(WebView view, int code, String why, String url) {
                if (!url.endsWith("/screen")) return;
                view.loadDataWithBaseURL(null, "<meta name=viewport content='width=device-width'>"
                        + "<body style='display:grid;place-content:center;height:90vh;text-align:center;font:18px sans-serif'>"
                        + "<p>No answer from " + TextUtils.htmlEncode(saved.getString("server", ""))
                        + "<br>Trying again. Go back to change the address.", "text/html", "utf-8", null);
                view.postDelayed(open, 10000);
            }
        });
        setContentView(web);
    }

    @Override
    protected void onStart() {
        super.onStart();
        if (saved.contains("server")) open.run();
        else askForServer();
    }

    @Override
    protected void onStop() {
        super.onStop();
        web.removeCallbacks(open);
        web.loadUrl("about:blank"); // leaving the page tells the server, which frees the book
    }

    @Override
    public void onWindowFocusChanged(boolean focused) {
        super.onWindowFocusChanged(focused);
        if (focused) web.setSystemUiVisibility(View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY | View.SYSTEM_UI_FLAG_FULLSCREEN
                | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION);
    }

    @Override
    public void onBackPressed() {
        askForServer();
    }

    private void askForServer() {
        EditText address = new EditText(this);
        address.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        address.setHint("192.168.0.50:8400");
        address.setText(saved.getString("server", ""));
        address.setSelectAllOnFocus(true);
        AlertDialog ask = new AlertDialog.Builder(this)
                .setTitle("Bookshelf server address")
                .setCancelable(saved.contains("server"))
                .setPositiveButton("Save", (dialog, button) -> {
                    String server = address.getText().toString().trim().replaceAll("/+(screen/*)?$", "");
                    if (!server.matches("(https?://)?[^\\s/:]+(:\\d+)?(/\\S*)?")) {
                        askForServer();
                        return;
                    }
                    if (!server.contains("://")) server = "http://" + server;
                    saved.edit().putString("server", server).apply();
                    web.removeCallbacks(open);
                    open.run();
                })
                .setNegativeButton("Close Bookshelf", (dialog, button) -> finish())
                .create();
        int margin = Math.round(22 * getResources().getDisplayMetrics().density);
        ask.setView(address, margin, 0, margin, 0);
        ask.show();
    }
}
