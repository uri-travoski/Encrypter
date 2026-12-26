package local.encrypter.snapshot;

import android.content.ContentResolver;
import android.content.Context;
import android.database.Cursor;
import android.net.Uri;
import android.provider.DocumentsContract;
import android.provider.DocumentsContract.Document;
import android.webkit.MimeTypeMap;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.StandardOpenOption;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Objects;
import java.util.Set;
import java.util.UUID;

final class SnapshotStorage {
    private static final String[] COLUMNS = {
        Document.COLUMN_DOCUMENT_ID, Document.COLUMN_DISPLAY_NAME, Document.COLUMN_MIME_TYPE,
        Document.COLUMN_SIZE, Document.COLUMN_LAST_MODIFIED, Document.COLUMN_FLAGS
    };
    private static final int KIT_SIZE = 52;
    private static final String STAGING_PREFIX = "snapshot-work-";
    private final Context context;
    private final ContentResolver resolver;

    SnapshotStorage(Context context) {
        this.context = context.getApplicationContext();
        resolver = this.context.getContentResolver();
    }

    static final class DocumentInfo {
        final String id;
        final String name;
        final String mime;
        final long size;
        final long modified;
        final int flags;

        DocumentInfo(Cursor cursor) {
            id = cursor.getString(0);
            name = cursor.getString(1);
            mime = cursor.getString(2);
            size = cursor.isNull(3) ? -1 : cursor.getLong(3);
            modified = cursor.isNull(4) ? 0 : cursor.getLong(4);
            flags = cursor.getInt(5);
        }

        boolean directory() {
            return Document.MIME_TYPE_DIR.equals(mime);
        }
    }

    static boolean validName(String name) {
        if (name == null || name.isEmpty() || name.endsWith(".") || name.endsWith(" ")
                || name.getBytes(StandardCharsets.UTF_8).length > 255) {
            return false;
        }
        for (int i = 0; i < name.length(); i++) {
            char c = name.charAt(i);
            if (c < 32 || c == 127 || "<>:\"/\\|?*".indexOf(c) >= 0) {
                return false;
            }
        }
        return true;
    }

    private DocumentInfo info(Uri document) throws IOException {
        try (Cursor rows = resolver.query(document, COLUMNS, null, null, null)) {
            if (rows == null || !rows.moveToFirst()) {
                throw new IOException("Android cannot read the selected file or folder.");
            }
            return new DocumentInfo(rows);
        }
    }

    private List<DocumentInfo> children(Uri folder) throws IOException {
        List<DocumentInfo> result = new ArrayList<>();
        Uri query = DocumentsContract.buildChildDocumentsUriUsingTree(folder, DocumentsContract.getDocumentId(folder));
        try (Cursor rows = resolver.query(query, COLUMNS, null, null, null)) {
            if (rows == null) {
                throw new IOException("Android cannot list the selected folder.");
            }
            while (rows.moveToNext()) {
                result.add(new DocumentInfo(rows));
            }
        }
        return result;
    }

    private Uri treeDocument(Uri tree, boolean writable) throws IOException {
        if (tree == null || !"content".equals(tree.getScheme()) || !DocumentsContract.isTreeUri(tree)) {
            throw new IOException("Select a folder using Android’s file picker.");
        }
        Uri folder = DocumentsContract.buildDocumentUriUsingTree(tree, DocumentsContract.getTreeDocumentId(tree));
        DocumentInfo record = info(folder);
        if (!record.directory() || (writable && (record.flags & Document.FLAG_DIR_SUPPORTS_CREATE) == 0)) {
            throw new IOException(writable ? "Choose a folder that allows new files." : "Choose a readable folder.");
        }
        return folder;
    }

    String documentName(Uri uri) throws IOException {
        return info(DocumentsContract.isTreeUri(uri) ? treeDocument(uri, false) : uri).name;
    }

    private static boolean inside(Uri candidate, Uri ancestor) {
        if (!candidate.getAuthority().equals(ancestor.getAuthority())) {
            return false;
        }
        String child = DocumentsContract.getDocumentId(candidate);
        String parent = DocumentsContract.getDocumentId(ancestor);
        if (child.equals(parent)) {
            return true;
        }
        return "com.android.externalstorage.documents".equals(ancestor.getAuthority())
            && child.startsWith(parent.endsWith(":") ? parent : parent + "/");
    }

    private static long transfer(InputStream input, OutputStream output, MessageDigest digest, long limit)
            throws IOException {
        byte[] buffer = new byte[128 * 1024];
        long count = 0;
        try {
            int length;
            while ((length = input.read(buffer)) != -1) {
                count += length;
                if (count > limit) {
                    throw new IOException("A selected file changed size or exceeded the expected size.");
                }
                if (output != null) {
                    output.write(buffer, 0, length);
                }
                if (digest != null) {
                    digest.update(buffer, 0, length);
                }
            }
        } finally {
            Arrays.fill(buffer, (byte) 0);
        }
        return count;
    }

    private InputStream read(Uri document) throws IOException {
        InputStream input = resolver.openInputStream(document);
        if (input == null) {
            throw new IOException("Android could not open a selected file.");
        }
        return input;
    }

    private void stageTree(Uri folder, File output, Set<String> visited, int depth) throws IOException {
        if (depth > 128 || !visited.add(DocumentsContract.getDocumentId(folder))) {
            throw new IOException("The source has too many nested folders or a folder loop.");
        }
        DocumentInfo initial = info(folder);
        Files.createDirectory(output.toPath());
        List<DocumentInfo> selected = children(folder);
        for (DocumentInfo item : selected) {
            if (!validName(item.name) || item.id == null || (item.flags & Document.FLAG_VIRTUAL_DOCUMENT) != 0) {
                throw new IOException("The selected folder contains an unsupported name or virtual file.");
            }
            Uri child = DocumentsContract.buildDocumentUriUsingTree(folder, item.id);
            File target = new File(output, item.name);
            if (item.directory()) {
                stageTree(child, target, visited, depth + 1);
            } else {
                if (item.size >= 0 && item.size > output.getUsableSpace()) {
                    throw new IOException("The phone needs more free space to stage these files.");
                }
                try (InputStream input = read(child);
                        OutputStream copy = Files.newOutputStream(target.toPath(), StandardOpenOption.CREATE_NEW)) {
                    long count = transfer(input, copy, null, item.size < 0 ? Long.MAX_VALUE : item.size);
                    if (item.size >= 0 && count != item.size) {
                        throw new IOException("A source file changed while it was being read. Close other editors and retry.");
                    }
                }
                DocumentInfo current = info(child);
                if (!Objects.equals(current.name, item.name) || current.size != item.size || current.modified != item.modified) {
                    throw new IOException("A source file changed while it was being read. Close other editors and retry.");
                }
                if (item.modified > 0) {
                    Files.setLastModifiedTime(target.toPath(), java.nio.file.attribute.FileTime.fromMillis(item.modified));
                }
            }
        }
        List<DocumentInfo> current = children(folder);
        Set<String> entries = new HashSet<>();
        for (DocumentInfo item : selected) {
            entries.add(item.id + "\u0000" + item.name + "\u0000" + item.mime);
        }
        for (DocumentInfo item : current) {
            if (!entries.remove(item.id + "\u0000" + item.name + "\u0000" + item.mime)) {
                throw new IOException("The selected folder changed while it was being read. Close other editors and retry.");
            }
        }
        if (!entries.isEmpty()) {
            throw new IOException("The selected folder changed while it was being read. Close other editors and retry.");
        }
        if (initial.modified > 0) {
            Files.setLastModifiedTime(output.toPath(), java.nio.file.attribute.FileTime.fromMillis(initial.modified));
        }
    }

    private void stageKit(Uri uri, File kit) throws IOException {
        if (uri == null || !DocumentsContract.isDocumentUri(context, uri) || info(uri).directory()) {
            throw new IOException("Choose a recovery kit file.");
        }
        try (InputStream input = read(uri);
                OutputStream output = Files.newOutputStream(kit.toPath(), StandardOpenOption.CREATE_NEW)) {
            if (transfer(input, output, null, KIT_SIZE) != KIT_SIZE) {
                throw new IOException("The selected recovery kit is incomplete.");
            }
        }
    }

    private void requireNew(Uri folder, String name) throws IOException {
        for (DocumentInfo child : children(folder)) {
            if (child.name != null && child.name.equalsIgnoreCase(name)) {
                throw new IOException("That name already exists. Choose a new name or destination folder.");
            }
        }
    }

    private Uri create(Uri folder, String mime, String name) throws IOException {
        requireNew(folder, name);
        Uri created = DocumentsContract.createDocument(resolver, folder, mime, name);
        if (created == null) {
            throw new IOException("Android could not create a new item in the destination.");
        }
        try {
            if (!name.equals(info(created).name)) {
                throw new IOException("The destination renamed an item. Choose a different folder.");
            }
        } catch (IOException | RuntimeException exception) {
            removeCreated(created);
            throw exception;
        }
        return created;
    }

    private boolean removeCreated(Uri uri) {
        if (uri == null) {
            return true;
        }
        try {
            return DocumentsContract.deleteDocument(resolver, uri);
        } catch (IOException | RuntimeException failure) {
            return false;
        }
    }

    private void exportFile(File local, Uri document) throws Exception {
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        long expected;
        try (InputStream input = Files.newInputStream(local.toPath());
                OutputStream output = resolver.openOutputStream(document, "w")) {
            if (output == null) {
                throw new IOException("Android could not write to the destination.");
            }
            expected = transfer(input, output, digest, Long.MAX_VALUE);
        }
        byte[] reference = digest.digest();
        try (InputStream check = read(document)) {
            if (transfer(check, null, digest, expected) != expected
                    || !MessageDigest.isEqual(reference, digest.digest())) {
                throw new IOException("The destination did not return exactly the bytes written.");
            }
        }
    }

    private static String mimeFor(String name) {
        int dot = name.lastIndexOf('.');
        String extension = dot < 0 ? "" : name.substring(dot + 1).toLowerCase(Locale.ROOT);
        String mime = MimeTypeMap.getSingleton().getMimeTypeFromExtension(extension);
        return mime == null ? "application/octet-stream" : mime;
    }

    private void exportTree(File local, Uri root) throws Exception {
        File[] entries = local.listFiles();
        if (entries == null) {
            throw new IOException("The verified staged folder is unavailable.");
        }
        for (File child : entries) {
            if (Files.isDirectory(child.toPath(), LinkOption.NOFOLLOW_LINKS)) {
                exportTree(child, create(root, Document.MIME_TYPE_DIR, child.getName()));
            } else if (Files.isRegularFile(child.toPath(), LinkOption.NOFOLLOW_LINKS)) {
                exportFile(child, create(root, mimeFor(child.getName()), child.getName()));
            } else {
                throw new IOException("The staged folder contains an unsupported item.");
            }
        }
    }

    @SuppressWarnings("ResultOfMethodCallIgnored")
    private static void clean(File file) {
        if (Files.isDirectory(file.toPath(), LinkOption.NOFOLLOW_LINKS)) {
            File[] entries = file.listFiles();
            if (entries != null) {
                for (File child : entries) {
                    clean(child);
                }
            }
        }
        file.delete();
    }

    void cleanStaging() {
        File[] stale = context.getCacheDir().listFiles((folder, name) -> name.startsWith(STAGING_PREFIX));
        if (stale != null) {
            for (File directory : stale) {
                clean(directory);
            }
        }
    }

    private void runNative(byte[] password, String... args) throws Exception {
        List<String> command = new ArrayList<>();
        command.add(new File(context.getApplicationInfo().nativeLibraryDir, "libvault.so").getAbsolutePath());
        command.addAll(Arrays.asList(args));
        Process process = new ProcessBuilder(command).redirectErrorStream(true).start();
        try {
            try (OutputStream stdin = process.getOutputStream()) {
                if (password != null) {
                    stdin.write(password);
                    stdin.write('\n');
                }
            }
            ByteArrayOutputStream message = new ByteArrayOutputStream();
            try (InputStream output = process.getInputStream()) {
                byte[] buffer = new byte[1024];
                int length;
                while ((length = output.read(buffer)) != -1) {
                    message.write(buffer, 0, Math.min(length, 4096 - message.size()));
                }
            }
            if (process.waitFor() != 0) {
                String detail = new String(message.toByteArray(), StandardCharsets.UTF_8).trim();
                throw new IOException(detail.isEmpty() ? "The snapshot engine did not complete." : detail);
            }
        } finally {
            process.destroy();
        }
    }

    void execute(String action, Uri source, Uri destination, Uri kitLocation, String name, byte[] password,
            java.util.function.Consumer<String> progress) throws Exception {
        boolean createSnapshot = "create".equals(action);
        boolean recover = "recover".equals(action);
        boolean verify = "verify".equals(action);
        Uri input = treeDocument(source, false);
        Uri output = verify ? null : treeDocument(destination, true);
        Uri kitFolder = createSnapshot ? treeDocument(kitLocation, true) : null;
        String kitName = name + ".recovery-kit";
        if (output != null) {
            if (!validName(name) || inside(output, input) || (kitFolder != null && inside(kitFolder, input))) {
                throw new IOException("Choose a valid new name and destinations outside the source folder.");
            }
            requireNew(output, name);
        }
        if (kitFolder != null) {
            if (output.equals(kitFolder)) {
                throw new IOException("Choose a separate folder for the recovery kit.");
            }
            requireNew(kitFolder, kitName);
        }

        File workspace = new File(context.getCacheDir(), STAGING_PREFIX + UUID.randomUUID());
        Files.createDirectory(workspace.toPath());
        File stagedInput = new File(workspace, "input");
        File stagedOutput = new File(workspace, "output");
        File kit = new File(workspace, "kit");
        Uri exportedOutput = null;
        Uri exportedKit = null;
        try {
            progress.accept("Reading the selected folder…");
            stageTree(input, stagedInput, new HashSet<>(), 0);
            String inputPath = stagedInput.getAbsolutePath();
            String outputPath = stagedOutput.getAbsolutePath();
            if (verify) {
                progress.accept("Verifying the encrypted snapshot…");
                runNative(password, action, inputPath);
                return;
            }
            if (createSnapshot) {
                progress.accept("Encrypting and verifying the snapshot…");
                runNative(password, action, inputPath, outputPath, kit.getAbsolutePath());
            } else if (recover) {
                stageKit(kitLocation, kit);
                progress.accept("Recovering with the offline kit…");
                runNative(null, action, inputPath, outputPath, kit.getAbsolutePath());
            } else {
                progress.accept("Decrypting and verifying the snapshot…");
                runNative(password, action, inputPath, outputPath);
            }

            progress.accept("Writing and checking the new files…");
            exportedOutput = create(output, Document.MIME_TYPE_DIR, name);
            exportTree(stagedOutput, exportedOutput);
            if (createSnapshot) {
                exportedKit = create(kitFolder, "application/octet-stream", kitName);
                exportFile(kit, exportedKit);
            }
        } catch (Exception failure) {
            boolean outputRemoved = removeCreated(exportedOutput);
            boolean kitRemoved = removeCreated(exportedKit);
            if (!outputRemoved || !kitRemoved) {
                throw new IOException("Android could not complete the export or remove the new partial files. Check the destinations before retrying.", failure);
            }
            throw failure;
        } finally {
            clean(workspace);
        }
    }
}
