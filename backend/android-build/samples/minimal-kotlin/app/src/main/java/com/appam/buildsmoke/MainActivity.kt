package com.appam.buildsmoke

import android.app.Activity
import android.os.Bundle
import android.widget.TextView

class MainActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        TextView(this).apply {
            text = "Appam generated Android project built successfully"
            textSize = 18f
            setPadding(32, 32, 32, 32)
        }.also(::setContentView)
    }
}
