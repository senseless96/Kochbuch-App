package de.kochbuch.app

import android.annotation.SuppressLint
import android.app.Activity
import android.app.AlertDialog
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.provider.MediaStore
import android.text.InputType
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.webkit.CookieManager
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import androidx.core.content.FileProvider
import androidx.swiperefreshlayout.widget.SwipeRefreshLayout
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import kotlin.concurrent.thread

class MainActivity : Activity() {

    private lateinit var root: FrameLayout
    private lateinit var refresh: SwipeRefreshLayout
    private lateinit var web: WebView
    private var errorView: View? = null

    private var fileCallback: ValueCallback<Array<Uri>>? = null
    private var cameraUri: Uri? = null
    private var pendingShare: String? = null

    private val prefs by lazy { getSharedPreferences("kochbuch", Context.MODE_PRIVATE) }
    private var serverUrl: String
        get() = prefs.getString("server", "") ?: ""
        set(v) = prefs.edit().putString("server", v).apply()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        root = FrameLayout(this).apply { setBackgroundColor(BG) }
        setContentView(root)
        buildWebView()
        pendingShare = sharedText(intent)

        if (serverUrl.isEmpty()) showSetup(null)
        else if (savedInstanceState == null || web.restoreState(savedInstanceState) == null) openStart()

        checkForUpdate()
    }

    // ------------------------------------------------------------------ WebView

    @SuppressLint("SetJavaScriptEnabled")
    private fun buildWebView() {
        web = WebView(this).apply {
            setBackgroundColor(BG)
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.mediaPlaybackRequiresUserGesture = true
            settings.cacheMode = WebSettings.LOAD_DEFAULT
            settings.userAgentString = settings.userAgentString + " KochbuchApp/" + BuildConfig.VERSION_NAME
            webViewClient = Client()
            webChromeClient = Chrome()
        }
        CookieManager.getInstance().setAcceptCookie(true)

        refresh = SwipeRefreshLayout(this).apply {
            setColorSchemeColors(ACCENT_TEXT)
            setProgressBackgroundColorSchemeColor(CARD)
            addView(web)
            setOnRefreshListener { web.reload() }
            // Nur ganz oben am Seitenanfang neu laden, sonst stört es beim Scrollen
            setOnChildScrollUpCallback { _, _ -> web.scrollY > 0 }
        }
        root.addView(refresh, ViewGroup.LayoutParams(-1, -1))
    }

    private fun openStart() {
        hideError()
        val share = pendingShare
        pendingShare = null
        val base = serverUrl.trimEnd('/')
        web.loadUrl(
            if (share != null) "$base/?url=" + URLEncoder.encode(share, "UTF-8")
            else "$base/"
        )
    }

    private fun isOwnPage(uri: Uri): Boolean {
        val server = Uri.parse(serverUrl)
        return uri.host == server.host && uri.port == server.port
    }

    private inner class Client : WebViewClient() {
        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
            val uri = request.url
            if (isOwnPage(uri)) return false
            // Fremde Links (z. B. Quelle eines Rezepts) im Browser öffnen
            try {
                startActivity(Intent(Intent.ACTION_VIEW, uri))
            } catch (_: ActivityNotFoundException) {
            }
            return true
        }

        override fun onPageFinished(view: WebView, url: String) {
            refresh.isRefreshing = false
            CookieManager.getInstance().flush()
        }

        override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
            if (request.isForMainFrame) {
                refresh.isRefreshing = false
                showError(error.description?.toString() ?: "")
            }
        }
    }

    private inner class Chrome : WebChromeClient() {
        override fun onShowFileChooser(
            view: WebView,
            callback: ValueCallback<Array<Uri>>,
            params: FileChooserParams
        ): Boolean {
            fileCallback?.onReceiveValue(null)
            fileCallback = callback
            val intent = if (params.isCaptureEnabled) cameraIntent() else null
            try {
                startActivityForResult(intent ?: params.createIntent(), REQ_FILE)
            } catch (_: ActivityNotFoundException) {
                fileCallback = null
                callback.onReceiveValue(null)
                return false
            }
            return true
        }
    }

    /** Kamera direkt öffnen ("📷 Fotografieren" im Foto-Import und beim Rezeptbild). */
    private fun cameraIntent(): Intent? {
        val dir = File(cacheDir, "camera").apply { mkdirs() }
        dir.listFiles()?.forEach { it.delete() }
        val file = File(dir, "foto-${System.currentTimeMillis()}.jpg")
        val uri = FileProvider.getUriForFile(this, "$packageName.files", file)
        cameraUri = uri
        val intent = Intent(MediaStore.ACTION_IMAGE_CAPTURE)
            .putExtra(MediaStore.EXTRA_OUTPUT, uri)
            .addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION or Intent.FLAG_GRANT_READ_URI_PERMISSION)
        return if (intent.resolveActivity(packageManager) != null) intent else null
    }

    @Deprecated("Activity-API")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (requestCode != REQ_FILE) return super.onActivityResult(requestCode, resultCode, data)
        val cb = fileCallback ?: return
        fileCallback = null
        if (resultCode != RESULT_OK) {
            cb.onReceiveValue(null)
            cameraUri = null
            return
        }
        val uris = mutableListOf<Uri>()
        data?.clipData?.let { clip -> for (i in 0 until clip.itemCount) uris += clip.getItemAt(i).uri }
        if (uris.isEmpty()) data?.data?.let { uris += it }
        if (uris.isEmpty()) cameraUri?.let { uris += it }
        cameraUri = null
        cb.onReceiveValue(if (uris.isEmpty()) null else uris.toTypedArray())
    }

    // ------------------------------------------------------------------ Teilen

    private fun sharedText(intent: Intent?): String? {
        if (intent?.action != Intent.ACTION_SEND) return null
        val text = intent.getStringExtra(Intent.EXTRA_TEXT) ?: return null
        return Regex("https?://\\S+").find(text)?.value ?: text
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        val share = sharedText(intent) ?: return
        pendingShare = share
        if (serverUrl.isNotEmpty()) openStart()
    }

    @Deprecated("Activity-API")
    override fun onBackPressed() {
        when {
            errorView != null && serverUrl.isNotEmpty() && web.canGoBack() -> { hideError(); web.goBack() }
            web.canGoBack() -> web.goBack()
            else -> @Suppress("DEPRECATION") super.onBackPressed()
        }
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        web.saveState(outState)
    }

    override fun onPause() {
        super.onPause()
        CookieManager.getInstance().flush()
    }

    // ------------------------------------------------------------------ Einrichtung & Fehler

    private fun showSetup(message: String?) {
        val box = page()
        box.addView(text("🍳", 44f))
        box.addView(text("Kochbuch einrichten", 22f, bold = true))
        box.addView(text(
            "Gib die Adresse deines Kochbuch-Servers ein, so wie du sie im Browser öffnest.",
            15f, color = MUTED
        ))
        val input = EditText(this).apply {
            hint = "http://192.168.178.20:8085"
            setText(serverUrl)
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            setTextColor(TEXT)
            setHintTextColor(MUTED)
            setSingleLine()
        }
        box.addView(input, wide())
        val status = text(message ?: "", 14f, color = Color.parseColor("#F2B8B5"))
        box.addView(status)
        val save = button("Verbinden")
        box.addView(save, wide())
        save.setOnClickListener {
            var url = input.text.toString().trim().trimEnd('/')
            if (url.isEmpty()) return@setOnClickListener
            if (!url.startsWith("http://") && !url.startsWith("https://")) url = "http://$url"
            save.isEnabled = false
            status.setTextColor(MUTED)
            status.text = "Verbinde …"
            thread {
                val ok = try {
                    val c = URL("$url/healthz").openConnection() as HttpURLConnection
                    c.connectTimeout = 5000
                    c.readTimeout = 5000
                    val code = c.responseCode
                    c.disconnect()
                    code == 200
                } catch (_: Exception) {
                    false
                }
                runOnUiThread {
                    save.isEnabled = true
                    if (ok) {
                        serverUrl = url
                        openStart()
                    } else {
                        status.setTextColor(Color.parseColor("#F2B8B5"))
                        status.text = "Unter dieser Adresse antwortet kein Kochbuch. " +
                            "Stimmt die Adresse und bist du im selben WLAN?"
                    }
                }
            }
        }
        showOverlay(box)
    }

    private fun showError(detail: String) {
        val box = page()
        box.addView(text("📡", 44f))
        box.addView(text("Kochbuch nicht erreichbar", 22f, bold = true))
        box.addView(text(
            "Bist du im Heimnetz (oder per VPN verbunden) und läuft der Server?\n\n$serverUrl",
            15f, color = MUTED
        ))
        if (detail.isNotBlank()) box.addView(text(detail, 12f, color = MUTED))
        val retry = button("Nochmal versuchen")
        retry.setOnClickListener { openStart() }
        box.addView(retry, wide())
        val change = button("Adresse ändern", primary = false)
        change.setOnClickListener { showSetup(null) }
        box.addView(change, wide())
        showOverlay(box)
    }

    private fun showOverlay(v: View) {
        hideError()
        errorView = v
        root.addView(v, ViewGroup.LayoutParams(-1, -1))
    }

    private fun hideError() {
        errorView?.let { root.removeView(it) }
        errorView = null
    }

    private fun page() = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        gravity = Gravity.CENTER
        setBackgroundColor(BG)
        val p = dp(28)
        setPadding(p, p, p, p)
        isClickable = true
    }

    private fun text(s: String, size: Float, bold: Boolean = false, color: Int = TEXT) = TextView(this).apply {
        text = s
        setTextSize(TypedValue.COMPLEX_UNIT_SP, size)
        setTextColor(color)
        gravity = Gravity.CENTER
        if (bold) setTypeface(typeface, android.graphics.Typeface.BOLD)
        setPadding(0, dp(6), 0, dp(6))
    }

    private fun button(label: String, primary: Boolean = true) = Button(this).apply {
        text = label
        isAllCaps = false
        setTextColor(if (primary) ACCENT_TEXT else TEXT)
        background = android.graphics.drawable.GradientDrawable().apply {
            cornerRadius = dp(24).toFloat()
            setColor(if (primary) ACCENT else CARD)
        }
    }

    private fun wide() = LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(10) }

    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    // ------------------------------------------------------------------ Updates

    /** Fragt bei GitHub nach einer neueren APK und bietet sie zum Herunterladen an. */
    private fun checkForUpdate() {
        val last = prefs.getLong("update_check", 0)
        if (System.currentTimeMillis() - last < 6 * 3600 * 1000) return
        thread {
            try {
                val c = URL("https://api.github.com/repos/${BuildConfig.UPDATE_REPO}/releases/latest")
                    .openConnection() as HttpURLConnection
                c.setRequestProperty("Accept", "application/vnd.github+json")
                c.connectTimeout = 8000
                c.readTimeout = 8000
                if (c.responseCode != 200) return@thread
                val json = JSONObject(c.inputStream.bufferedReader().readText())
                prefs.edit().putLong("update_check", System.currentTimeMillis()).apply()
                val code = json.optString("tag_name").substringAfterLast('-').toIntOrNull() ?: return@thread
                if (code <= BuildConfig.VERSION_CODE) return@thread
                val assets = json.optJSONArray("assets") ?: return@thread
                var apk: String? = null
                for (i in 0 until assets.length()) {
                    val a = assets.getJSONObject(i)
                    if (a.optString("name").endsWith(".apk")) apk = a.optString("browser_download_url")
                }
                val link = apk ?: return@thread
                runOnUiThread {
                    if (isFinishing) return@runOnUiThread
                    AlertDialog.Builder(this)
                        .setTitle("Neue Version verfügbar")
                        .setMessage("Version 1.$code der Kochbuch-App ist da. Jetzt herunterladen und installieren?")
                        .setPositiveButton("Herunterladen") { _, _ ->
                            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(link)))
                        }
                        .setNegativeButton("Später", null)
                        .show()
                }
            } catch (_: Exception) {
            }
        }
    }

    companion object {
        private const val REQ_FILE = 1
        private val BG = Color.parseColor("#1F2116")
        private val CARD = Color.parseColor("#383A2D")
        private val ACCENT = Color.parseColor("#304C33")
        private val ACCENT_TEXT = Color.parseColor("#C8ECC8")
        private val TEXT = Color.parseColor("#E6E5D6")
        private val MUTED = Color.parseColor("#A8AA98")
    }
}
