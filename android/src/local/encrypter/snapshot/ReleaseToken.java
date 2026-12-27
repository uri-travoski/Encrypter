package local.encrypter.snapshot;

import android.content.SharedPreferences;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.util.Arrays;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

final class ReleaseToken {
    private static final String ENTRY = "encrypted_release_token";
    private static final String KEY = "encrypter_release_token_v1";
    private static final String STORE = "AndroidKeyStore";
    private static final int IV_LENGTH = 12;
    private static final int TAG_BITS = 128;
    private final SharedPreferences preferences;

    ReleaseToken(SharedPreferences preferences) {
        this.preferences = preferences;
    }

    boolean saved() {
        return preferences.contains(ENTRY);
    }

    private KeyStore keystore() throws Exception {
        KeyStore keys = KeyStore.getInstance(STORE);
        keys.load(null);
        return keys;
    }

    String read() throws Exception {
        String encrypted = preferences.getString(ENTRY, null);
        if (encrypted == null) {
            return "";
        }
        byte[] record = Base64.decode(encrypted, Base64.NO_WRAP);
        if (record.length <= IV_LENGTH + TAG_BITS / 8 || record.length > 400) {
            throw new IOException("Invalid encrypted release token");
        }
        SecretKey key = (SecretKey) keystore().getKey(KEY, null);
        if (key == null) {
            throw new IOException("Release token key unavailable");
        }
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.DECRYPT_MODE, key, new GCMParameterSpec(TAG_BITS, record, 0, IV_LENGTH));
        byte[] clear = cipher.doFinal(record, IV_LENGTH, record.length - IV_LENGTH);
        try {
            return new String(clear, StandardCharsets.UTF_8);
        } finally {
            Arrays.fill(clear, (byte) 0);
        }
    }

    void write(String token) throws Exception {
        SecretKey key = (SecretKey) keystore().getKey(KEY, null);
        if (key == null) {
            KeyGenerator generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, STORE);
            generator.init(new KeyGenParameterSpec.Builder(KEY,
                KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build());
            key = generator.generateKey();
        }
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, key);
        byte[] iv = cipher.getIV();
        if (iv.length != IV_LENGTH) {
            throw new IOException("Invalid release token IV");
        }
        byte[] clear = token.getBytes(StandardCharsets.UTF_8);
        try {
            byte[] sealed = cipher.doFinal(clear);
            byte[] record = Arrays.copyOf(iv, iv.length + sealed.length);
            System.arraycopy(sealed, 0, record, iv.length, sealed.length);
            if (!preferences.edit().putString(ENTRY, Base64.encodeToString(record, Base64.NO_WRAP)).commit()) {
                throw new IOException("Could not save the encrypted release token");
            }
        } finally {
            Arrays.fill(clear, (byte) 0);
        }
    }

    void forget() throws Exception {
        KeyStore keys = keystore();
        if (keys.containsAlias(KEY)) {
            keys.deleteEntry(KEY);
        }
        if (!preferences.edit().remove(ENTRY).commit()) {
            throw new IOException("Could not clear the encrypted release token");
        }
    }
}
