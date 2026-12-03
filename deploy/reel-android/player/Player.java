package com.quislab.reelplayer;

import android.app.Activity;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.graphics.Color;
import android.graphics.Outline;
import android.graphics.SurfaceTexture;
import android.media.MediaPlayer;
import android.os.Bundle;
import android.view.Gravity;
import android.view.Surface;
import android.view.TextureView;
import android.view.View;
import android.view.ViewOutlineProvider;
import android.view.WindowManager;
import android.widget.FrameLayout;
import java.io.File;
import java.io.IOException;

public final class Player extends Activity implements TextureView.SurfaceTextureListener {
    private MediaPlayer player;
    private Surface surface;
    private View marker;
    private final BroadcastReceiver play = new BroadcastReceiver() {
        @Override public void onReceive(Context context, Intent intent) {
            if (player != null) {
                player.start();
                marker.setVisibility(View.GONE);
            }
        }
    };

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        FrameLayout pane = new FrameLayout(this);
        pane.setBackgroundColor(Color.BLACK);
        TextureView video = new TextureView(this);
        video.setOutlineProvider(new ViewOutlineProvider() {
            @Override public void getOutline(View view, Outline outline) {
                outline.setRoundRect(0, 0, view.getWidth(), view.getHeight(), 18);
            }
        });
        video.setClipToOutline(true);
        video.setSurfaceTextureListener(this);
        FrameLayout.LayoutParams box = new FrameLayout.LayoutParams(392, 522, Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL);
        box.bottomMargin = 14;
        pane.addView(video, box);
        // The recorder trims the pre-roll at the first frame where this marker disappears.
        marker = new View(this);
        marker.setBackgroundColor(Color.MAGENTA);
        pane.addView(marker, new FrameLayout.LayoutParams(40, 40, Gravity.BOTTOM | Gravity.LEFT));
        setContentView(pane);
        registerReceiver(play, new IntentFilter("com.quislab.reelplayer.PLAY"));
    }

    @Override public void onSurfaceTextureAvailable(SurfaceTexture texture, int width, int height) {
        surface = new Surface(texture);
        player = new MediaPlayer();
        try {
            player.setDataSource(new File(getExternalMediaDirs()[0], "clip.mp4").getPath());
            player.setSurface(surface);
            player.setVolume(0, 0);
            player.prepare();
            player.seekTo(0);
        } catch (IOException e) {
            throw new IllegalStateException("Cannot open staged Reel", e);
        }
    }
    @Override public boolean onSurfaceTextureDestroyed(SurfaceTexture texture) {
        player.release();
        player = null;
        surface.release();
        return true;
    }
    @Override public void onSurfaceTextureSizeChanged(SurfaceTexture texture, int w, int h) {}
    @Override public void onSurfaceTextureUpdated(SurfaceTexture texture) {}
    @Override public void onDestroy() {
        unregisterReceiver(play);
        super.onDestroy();
    }
}
