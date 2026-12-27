package local.encrypter.snapshot;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.Insets;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.text.Editable;
import android.text.InputFilter;
import android.text.InputType;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowManager;
import android.view.inputmethod.InputMethodManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.TextView;

import java.nio.ByteBuffer;
import java.nio.CharBuffer;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;

public final class SnapshotActivity extends Activity {
    private enum Mode {
        CREATE("Create", "Create snapshot", "Encrypt a copy of a folder. Save the recovery kit in a separate location."),
        VERIFY("Verify", "Verify snapshot", "Check an encrypted snapshot with its password."),
        RESTORE("Restore", "Restore files", "Unlock a snapshot with its password and save its files to a new folder."),
        RECOVER("Recover", "Recover with kit", "Use an offline recovery kit to save the snapshot’s files to a new folder.");

        final String label;
        final String action;
        final String instruction;

        Mode(String label, String action, String instruction) {
            this.label = label;
            this.action = action;
            this.instruction = instruction;
        }
    }

    private static final int SOURCE = 1;
    private static final int DESTINATION = 2;
    private static final int KIT = 3;
    private static final ExecutorService WORKER = Executors.newSingleThreadExecutor();
    private static final AtomicBoolean STARTED = new AtomicBoolean();
    private static final int INK = Color.rgb(24, 42, 41);
    private static final int SUBTLE = Color.rgb(61, 80, 78);

    private Mode mode = Mode.CREATE;
    private Uri source;
    private Uri destination;
    private Uri kit;
    private LinearLayout page;
    private LinearLayout form;
    private TextView status;
    private ProgressBar progress;
    private Button sourceButton;
    private Button destinationButton;
    private Button kitButton;
    private EditText name;
    private EditText password;
    private EditText confirmation;
    private boolean working;
    private SnapshotStorage storage;
    private ReleaseUpdates releaseUpdates;

    @Override
    public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        getWindow().getDecorView().setSystemUiVisibility(
            View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);
        storage = new SnapshotStorage(this);
        releaseUpdates = new ReleaseUpdates(this);
        if (STARTED.compareAndSet(false, true)) {
            WORKER.execute(storage::cleanStaging);
        }
        if (state != null) {
            mode = Mode.valueOf(state.getString("mode", Mode.CREATE.name()));
            source = state.getParcelable("source");
            destination = state.getParcelable("destination");
            kit = state.getParcelable("kit");
        }

        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        scroll.addView(page);
        setContentView(scroll);
        page.setPadding(dp(20), dp(24), dp(20), dp(24));
        if (Build.VERSION.SDK_INT >= 30) {
            scroll.setOnApplyWindowInsetsListener((view, insets) -> {
                Insets safe = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
                Insets keyboard = insets.getInsets(WindowInsets.Type.ime());
                page.setPadding(dp(20) + safe.left, dp(24) + safe.top,
                                dp(20) + safe.right, dp(24) + Math.max(safe.bottom, keyboard.bottom));
                return insets;
            });
        }

        TextView title = paragraph(page, "Encrypter Snapshots", 28, INK);
        title.setTypeface(null, Typeface.BOLD);
        title.setAccessibilityHeading(true);

        form = new LinearLayout(this);
        form.setOrientation(LinearLayout.VERTICAL);
        page.addView(form);
        progress = new ProgressBar(this);
        LinearLayout.LayoutParams progressLayout = new LinearLayout.LayoutParams(dp(36), dp(36));
        progressLayout.gravity = Gravity.CENTER_HORIZONTAL;
        progressLayout.topMargin = dp(16);
        page.addView(progress, progressLayout);
        progress.setVisibility(View.GONE);

        status = paragraph(page, "", 16, INK);
        status.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        status.setTextIsSelectable(true);
        button(page, "Check for updates…", releaseUpdates::manual);
        renderForm();
        if (state != null && name != null) {
            name.setText(state.getString("name", ""));
        }
        releaseUpdates.startup();
    }

    @Override
    protected void onResume() {
        super.onResume();
        releaseUpdates.setForeground(true);
    }

    @Override
    protected void onPause() {
        releaseUpdates.setForeground(false);
        super.onPause();
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private TextView paragraph(LinearLayout parent, String content, int size, int color) {
        TextView text = new TextView(this);
        text.setText(content);
        text.setTextColor(color);
        text.setTextSize(size);
        LinearLayout.LayoutParams layout = new LinearLayout.LayoutParams(-1, -2);
        layout.topMargin = dp(12);
        parent.addView(text, layout);
        return text;
    }

    private Button button(LinearLayout parent, String text, Runnable callback) {
        Button button = new Button(this);
        button.setText(text);
        button.setAllCaps(false);
        button.setMinHeight(dp(48));
        button.setOnClickListener(view -> callback.run());
        parent.addView(button, new LinearLayout.LayoutParams(-1, -2));
        return button;
    }

    private EditText entry(String title, boolean secret) {
        TextView label = paragraph(form, title, 16, INK);
        EditText field = new EditText(this);
        field.setId(View.generateViewId());
        label.setLabelFor(field.getId());
        field.setSingleLine(true);
        field.setSaveEnabled(false);
        if (secret) {
            field.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
            field.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);
        } else {
            field.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_CAP_SENTENCES);
            field.setFilters(new InputFilter[]{new InputFilter.LengthFilter(80)});
        }
        form.addView(field);
        return field;
    }

    private void clearPasswords() {
        if (password != null) {
            password.getText().clear();
        }
        if (confirmation != null) {
            confirmation.getText().clear();
        }
    }

    private void select(Mode selected) {
        if (working || mode == selected) {
            return;
        }
        clearPasswords();
        if (mode == Mode.CREATE || selected == Mode.CREATE) {
            source = null;
        }
        destination = null;
        kit = null;
        mode = selected;
        status.setText("");
        renderForm();
    }

    private void renderForm() {
        form.removeAllViews();
        for (int row = 0; row < 2; row++) {
            LinearLayout choices = new LinearLayout(this);
            choices.setOrientation(LinearLayout.HORIZONTAL);
            form.addView(choices);
            for (int column = 0; column < 2; column++) {
                Mode option = Mode.values()[row * 2 + column];
                Button tab = button(choices, option.label, () -> select(option));
                tab.setLayoutParams(new LinearLayout.LayoutParams(0, -2, 1));
                tab.setSelected(option == mode);
                if (option == mode) {
                    tab.setTextColor(Color.rgb(16, 94, 78));
                    tab.setTypeface(null, Typeface.BOLD);
                }
            }
        }
        TextView heading = paragraph(form, mode.action, 22, INK);
        heading.setAccessibilityHeading(true);
        heading.setTypeface(null, Typeface.BOLD);
        paragraph(form, mode.instruction, 16, SUBTLE);

        sourceButton = button(form, "", () -> pick(SOURCE, false, false));
        destinationButton = null;
        kitButton = null;
        name = null;
        password = null;
        confirmation = null;
        if (mode != Mode.VERIFY) {
            destinationButton = button(form, "", () -> pick(DESTINATION, true, false));
            name = entry(mode == Mode.CREATE ? "New snapshot folder name" : "New restored folder name", false);
            name.setText(mode == Mode.CREATE ? "Encrypted snapshot" : "Restored files");
        }
        if (mode == Mode.CREATE || mode == Mode.RECOVER) {
            kitButton = button(form, "", () -> pick(KIT, mode == Mode.CREATE, mode == Mode.RECOVER));
        }
        if (mode != Mode.RECOVER) {
            password = entry(mode == Mode.CREATE ? "New snapshot password" : "Snapshot password", true);
            if (mode == Mode.CREATE) {
                confirmation = entry("Confirm snapshot password", true);
            }
        }
        button(form, mode.action, this::start);
        refreshPickers();
    }

    private void updatePicker(Button button, String label, Uri selection) {
        if (button == null) {
            return;
        }
        button.setTag(selection);
        button.setText(selection == null ? label : label + " · Selected");
        if (selection != null) {
            WORKER.execute(() -> {
                try {
                    String selected = storage.documentName(selection);
                    runOnUiThread(() -> {
                        if (button.isAttachedToWindow() && selection.equals(button.getTag())) {
                            button.setText(label + " · " + selected);
                        }
                    });
                } catch (Exception ignored) {
                    // Validation runs when the operation begins.
                }
            });
        }
    }

    private void refreshPickers() {
        updatePicker(sourceButton, mode == Mode.CREATE ? "Choose source folder" : "Choose encrypted snapshot folder", source);
        updatePicker(destinationButton, "Choose destination folder", destination);
        updatePicker(kitButton, mode == Mode.CREATE ? "Choose separate kit folder" : "Choose offline recovery kit", kit);
    }

    private void pick(int request, boolean writable, boolean document) {
        Intent intent = new Intent(document ? Intent.ACTION_OPEN_DOCUMENT : Intent.ACTION_OPEN_DOCUMENT_TREE);
        if (document) {
            intent.addCategory(Intent.CATEGORY_OPENABLE);
            intent.setType("*/*");
        }
        intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        if (writable) {
            intent.addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
        }
        try {
            startActivityForResult(intent, request);
        } catch (android.content.ActivityNotFoundException missing) {
            status.setText("Android’s file picker is unavailable.");
        }
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (result != RESULT_OK || data == null || data.getData() == null) {
            return;
        }
        if (request == SOURCE) {
            source = data.getData();
        } else if (request == DESTINATION) {
            destination = data.getData();
        } else if (request == KIT) {
            kit = data.getData();
        }
        refreshPickers();
    }

    private byte[] passwordBytes() {
        if (mode == Mode.RECOVER) {
            return null;
        }
        Editable text = password.getText();
        if (text.length() == 0 || text.length() > 4096) {
            throw new IllegalArgumentException("Enter a password between 1 and 4096 UTF-8 bytes.");
        }
        if (confirmation != null && !TextUtils.equals(text, confirmation.getText())) {
            throw new IllegalArgumentException("The two passwords must match.");
        }
        for (int i = 0; i < text.length(); i++) {
            char value = text.charAt(i);
            if (value == '\r' || value == '\n') {
                throw new IllegalArgumentException("The password must fit on a single line.");
            }
        }
        char[] chars = new char[text.length()];
        text.getChars(0, text.length(), chars, 0);
        ByteBuffer encoded = null;
        try {
            encoded = StandardCharsets.UTF_8.encode(CharBuffer.wrap(chars));
            if (encoded.remaining() > 4096) {
                throw new IllegalArgumentException("Keep the password within 4096 UTF-8 bytes.");
            }
            byte[] bytes = new byte[encoded.remaining()];
            encoded.get(bytes);
            return bytes;
        } finally {
            Arrays.fill(chars, '\0');
            if (encoded != null && encoded.hasArray()) {
                Arrays.fill(encoded.array(), (byte) 0);
            }
        }
    }

    private static void enable(View view, boolean enabled) {
        view.setEnabled(enabled);
        if (view instanceof LinearLayout) {
            LinearLayout group = (LinearLayout) view;
            for (int i = 0; i < group.getChildCount(); i++) {
                enable(group.getChildAt(i), enabled);
            }
        }
    }

    private void start() {
        if (working) {
            return;
        }
        if (source == null || (mode != Mode.VERIFY && destination == null)
                || ((mode == Mode.CREATE || mode == Mode.RECOVER) && kit == null)) {
            status.setText("Choose every required file and folder first.");
            return;
        }
        String target = name == null ? "" : name.getText().toString();
        if (name != null && !SnapshotStorage.validName(target)) {
            status.setText("Enter a valid new folder name.");
            name.requestFocus();
            return;
        }
        byte[] secret;
        try {
            secret = passwordBytes();
        } catch (IllegalArgumentException invalid) {
            status.setText(invalid.getMessage());
            return;
        }
        if (getCurrentFocus() != null) {
            getSystemService(InputMethodManager.class)
                .hideSoftInputFromWindow(getCurrentFocus().getWindowToken(), 0);
        }
        clearPasswords();
        Uri input = source;
        Uri output = destination;
        Uri recoveryKit = kit;
        Mode operation = mode;
        working = true;
        enable(form, false);
        progress.setVisibility(View.VISIBLE);
        status.setText("Preparing the selected files…");
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);

        WORKER.execute(() -> {
            String message;
            try {
                storage.execute(operation.name().toLowerCase(java.util.Locale.ROOT), input, output, recoveryKit,
                                target, secret, text -> runOnUiThread(() -> status.setText(text)));
                if (operation == Mode.CREATE) {
                    message = "Created and verified " + target + ". Keep its recovery kit offline.";
                } else if (operation == Mode.VERIFY) {
                    message = "The encrypted snapshot passed verification.";
                } else {
                    message = "Recovered files are available in " + target + ".";
                }
            } catch (Exception failure) {
                String detail = failure.getMessage();
                if (failure instanceof SecurityException) {
                    detail = "Android denied access. Choose the files and folders again.";
                }
                message = "Operation failed. " + (detail == null ? "Check the selected files and free space." : detail);
            } finally {
                if (secret != null) {
                    Arrays.fill(secret, (byte) 0);
                }
            }
            String outcome = message;
            runOnUiThread(() -> {
                if (!isDestroyed()) {
                    working = false;
                    enable(form, true);
                    progress.setVisibility(View.GONE);
                    status.setText(outcome);
                    getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
                }
            });
        });
    }

    @Override
    public void onBackPressed() {
        if (working) {
            status.setText("Keep Encrypter open until the operation finishes.");
        } else {
            super.onBackPressed();
        }
    }

    @Override
    protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        state.putString("mode", mode.name());
        state.putParcelable("source", source);
        state.putParcelable("destination", destination);
        state.putParcelable("kit", kit);
        if (name != null) {
            state.putString("name", name.getText().toString());
        }
    }
}
