package local.encrypter.snapshot;

import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.text.InputFilter;
import android.text.InputType;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.math.BigInteger;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import javax.net.ssl.HttpsURLConnection;

final class ReleaseUpdates {
    private static final String API = "https://api.github.com/repos/uri-travoski/Encrypter/releases/latest";
    private static final String RELEASE_PAGE = "https://github.com/uri-travoski/Encrypter/releases/latest";
    private static final String CHECKED = "last_success";
    private static final long CHECK_INTERVAL = TimeUnit.DAYS.toMillis(1);
    private static final int MAX_RESPONSE = 1024 * 1024;
    private static final Pattern STABLE_VERSION = Pattern.compile(
        "v?(0|[1-9][0-9]{0,31})\\.(0|[1-9][0-9]{0,31})\\.(0|[1-9][0-9]{0,31})");
    private static final Pattern FINE_GRAINED_TOKEN = Pattern.compile("github_pat_[A-Za-z0-9_]{16,256}");
    private static final ExecutorService NETWORK = Executors.newSingleThreadExecutor();

    private final SnapshotActivity activity;
    private final SharedPreferences preferences;
    private final ReleaseToken savedToken;
    private boolean checking;
    private boolean foreground;
    private Runnable deferredResult;

    ReleaseUpdates(SnapshotActivity activity) {
        this.activity = activity;
        preferences = activity.getSharedPreferences("release_updates", 0);
        savedToken = new ReleaseToken(preferences);
    }

    void startup() {
        long now = System.currentTimeMillis();
        long last = preferences.getLong(CHECKED, 0);
        if (last <= 0 || last > now || now - last >= CHECK_INTERVAL) {
            check(false, "", false);
        }
    }

    void setForeground(boolean active) {
        foreground = active;
        if (active && deferredResult != null) {
            Runnable result = deferredResult;
            deferredResult = null;
            result.run();
        }
    }

    void manual() {
        if (checking) {
            inform("Checking for updates", "A release check is already running.");
            return;
        }

        LinearLayout fields = new LinearLayout(activity);
        fields.setOrientation(LinearLayout.VERTICAL);
        int inset = Math.round(24 * activity.getResources().getDisplayMetrics().density);
        fields.setPadding(inset, 0, inset, 0);

        EditText token = new EditText(activity);
        token.setId(View.generateViewId());
        token.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        token.setSingleLine();
        token.setSaveEnabled(false);
        token.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);
        token.setFilters(new InputFilter[]{new InputFilter.LengthFilter(300)});
        TextView label = new TextView(activity);
        label.setText("Fine-grained GitHub token (optional)");
        label.setLabelFor(token.getId());
        fields.addView(label);
        fields.addView(token);

        CheckBox remember = new CheckBox(activity);
        remember.setText("Remember this token on this device");
        fields.addView(remember);
        Button forget = null;
        if (savedToken.saved()) {
            TextView saved = new TextView(activity);
            saved.setText("Leave the field empty to use the saved token.");
            fields.addView(saved);
            forget = new Button(activity);
            forget.setAllCaps(false);
            forget.setText("Forget saved token");
            fields.addView(forget);
        }

        AlertDialog dialog = new AlertDialog.Builder(activity)
            .setTitle("Check for updates")
            .setMessage("For a private repository, use a fine-grained token limited to Encrypter "
                + "with Contents read access. A remembered token is encrypted for future checks.")
            .setView(fields)
            .setNegativeButton("Cancel", null)
            .setNeutralButton("Open GitHub", (window, button) -> openReleases())
            .setPositiveButton("Check", null)
            .create();
        dialog.setOnDismissListener(window -> token.getText().clear());
        dialog.getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        dialog.show();
        if (forget != null) {
            forget.setOnClickListener(view -> {
                dialog.dismiss();
                forgetToken();
            });
        }
        dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(view -> {
            String value = token.getText().toString().trim();
            if (!value.isEmpty() && !FINE_GRAINED_TOKEN.matcher(value).matches()) {
                token.setError("Enter a fine-grained GitHub token or leave this field empty.");
                return;
            }
            if (remember.isChecked() && value.isEmpty()) {
                token.setError("Enter the token you want to remember.");
                return;
            }
            dialog.dismiss();
            check(true, value, remember.isChecked());
        });
    }

    private void forgetToken() {
        checking = true;
        NETWORK.execute(() -> {
            String result;
            try {
                savedToken.forget();
                result = "The saved GitHub token was removed.";
            } catch (Exception failure) {
                result = "Android could not remove the saved token. Try again in the update checker.";
            }
            String message = result;
            activity.runOnUiThread(() -> {
                checking = false;
                if (foreground && !activity.isFinishing() && !activity.isDestroyed()) {
                    inform("Check for updates", message);
                }
            });
        });
    }

    private void check(boolean manual, String token, boolean remember) {
        if (checking) {
            return;
        }
        checking = true;
        NETWORK.execute(() -> {
            String candidate = null;
            String error = null;
            try {
                String credential = token;
                if (credential.isEmpty()) {
                    try {
                        credential = savedToken.read();
                    } catch (Exception failure) {
                        if (manual) {
                            throw new CheckFailure("Android could not read the saved GitHub token. Forget it or enter a new token.");
                        }
                    }
                }
                String installed = activity.getPackageManager()
                    .getPackageInfo(activity.getPackageName(), 0).versionName;
                candidate = fetchLatest(installed, credential);
                preferences.edit().putLong(CHECKED, System.currentTimeMillis()).apply();
                if (remember) {
                    try {
                        savedToken.write(token);
                    } catch (Exception failure) {
                        error = "The release check completed. Android could not remember the token securely.";
                    }
                }
            } catch (CheckFailure expected) {
                error = expected.getMessage();
            } catch (Exception failure) {
                error = "GitHub could not complete the release check. Check your connection and try again.";
            }
            String available = candidate;
            String failure = error;
            activity.runOnUiThread(() -> finishCheck(manual, available, failure));
        });
    }

    private void finishCheck(boolean manual, String available, String failure) {
        checking = false;
        if (activity.isFinishing() || activity.isDestroyed()) {
            return;
        }
        Runnable present = () -> {
            if (available != null) {
                new AlertDialog.Builder(activity)
                    .setTitle("Update available")
                    .setMessage("Encrypter " + available + " is available on GitHub."
                        + (failure == null ? "" : "\n\n" + failure))
                    .setNegativeButton("Later", null)
                    .setPositiveButton("Open GitHub", (window, button) -> openReleases())
                    .show();
            } else if (manual && failure != null) {
                inform("Update check unavailable", failure);
            } else if (manual) {
                inform("Check for updates", "No newer stable version was found.");
            }
        };
        if (foreground) {
            present.run();
        } else {
            deferredResult = present;
        }
    }

    private void inform(String title, String message) {
        new AlertDialog.Builder(activity).setTitle(title).setMessage(message)
            .setPositiveButton("OK", null).show();
    }

    private void openReleases() {
        try {
            activity.startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(RELEASE_PAGE)));
        } catch (ActivityNotFoundException failure) {
            inform("GitHub releases", "Android couldn’t find a browser to open GitHub.");
        }
    }

    private static String fetchLatest(String installed, String token) throws Exception {
        HttpsURLConnection request = (HttpsURLConnection) new URL(API).openConnection();
        try {
            request.setConnectTimeout(7000);
            request.setReadTimeout(7000);
            request.setInstanceFollowRedirects(false);
            request.setUseCaches(false);
            request.setRequestProperty("Accept", "application/vnd.github+json");
            request.setRequestProperty("User-Agent", "Encrypter-Android");
            request.setRequestProperty("X-GitHub-Api-Version", "2022-11-28");
            if (!token.isEmpty()) {
                request.setRequestProperty("Authorization", "Bearer " + token);
            }

            int code = request.getResponseCode();
            if (code == 401 || code == 403 || code == 404) {
                if ("0".equals(request.getHeaderField("X-RateLimit-Remaining"))) {
                    throw new CheckFailure("GitHub’s release check limit has been reached. Try again later.");
                }
                throw new CheckFailure("The release is unavailable or GitHub denied access. For a private "
                    + "repository, check with a fine-grained token that has Contents read access, "
                    + "or sign in on GitHub in your browser.");
            }
            if (code == 429) {
                throw new CheckFailure("GitHub’s release check limit has been reached. Try again later.");
            }
            if (code != 200) {
                throw new CheckFailure("GitHub could not complete the release check. Try again later.");
            }

            try (InputStream input = request.getInputStream()) {
                ByteArrayOutputStream body = new ByteArrayOutputStream();
                byte[] buffer = new byte[8192];
                int count;
                while ((count = input.read(buffer)) != -1) {
                    if (body.size() + count > MAX_RESPONSE) {
                        throw new IOException("Release response too large");
                    }
                    body.write(buffer, 0, count);
                }
                JSONObject release = new JSONObject(new String(body.toByteArray(), StandardCharsets.UTF_8));
                Object draft = release.opt("draft");
                Object prerelease = release.opt("prerelease");
                if (!(draft instanceof Boolean) || !(prerelease instanceof Boolean)) {
                    throw new CheckFailure("GitHub did not return recognizable release information.");
                }
                if ((Boolean) draft || (Boolean) prerelease) {
                    return null;
                }
                Object value = release.opt("tag_name");
                if (!(value instanceof String)) {
                    throw new CheckFailure("GitHub did not return a recognizable release tag.");
                }
                try {
                    return isNewerStable((String) value, installed) ? (String) value : null;
                } catch (IllegalArgumentException invalid) {
                    throw new CheckFailure("The release tag or installed version is not a supported stable version.");
                }
            }
        } finally {
            request.disconnect();
        }
    }

    static boolean isNewerStable(String candidate, String installed) {
        if (candidate == null || installed == null) {
            throw new IllegalArgumentException("Missing version");
        }
        Matcher latest = STABLE_VERSION.matcher(candidate);
        Matcher current = STABLE_VERSION.matcher(installed);
        if (!latest.matches() || !current.matches()) {
            throw new IllegalArgumentException("Unsupported version");
        }
        for (int i = 1; i <= 3; i++) {
            int comparison = new BigInteger(latest.group(i)).compareTo(new BigInteger(current.group(i)));
            if (comparison != 0) {
                return comparison > 0;
            }
        }
        return false;
    }

    private static final class CheckFailure extends IOException {
        CheckFailure(String message) {
            super(message);
        }
    }
}
