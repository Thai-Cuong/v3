package media

import (
	"context"
	"crypto/md5"
	"crypto/rand"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strconv"
	"strings"
)

// MixOptions mirrors 100% of V1's render_engine.py & video_mix_service.py parameters
// while keeping backwards compatibility with V2 field aliases (`mirror`, `zoom`, `trim_start`).
type MixOptions struct {
	AndroidClean *bool   `json:"android_clean,omitempty"`
	FlipH        bool    `json:"flip_h"`
	Mirror       bool    `json:"mirror"` // alias for FlipH
	FlipV        bool    `json:"flip_v"`
	Speed        float64 `json:"speed"`
	CropZoom     float64 `json:"crop_zoom"` // V1 percentage (0..15, e.g. 3.0 = 3% crop)
	Zoom         float64 `json:"zoom"`      // V2 multiplier alias (e.g. 1.04 = 4%)
	Start        float64 `json:"start"`     // V1 start_trim seconds
	TrimStart    float64 `json:"trim_start"`
	TrimEnd      float64 `json:"trim_end"` // seconds trimmed off the end
	Duration     float64 `json:"duration"` // optional explicit duration
	Width        int     `json:"width"`
	Height       int     `json:"height"`
	FPS          int     `json:"fps"`
	Fit          string  `json:"fit"` // "cover" (default, no black bars) or "contain"
	Brightness   float64 `json:"brightness"`
	Contrast     float64 `json:"contrast"`
	Saturation   float64 `json:"saturation"`
	Sharpen      float64 `json:"sharpen"`
	AudioPitch   float64 `json:"audio_pitch"`
	Volume       float64 `json:"volume"`
	Mute         bool    `json:"mute"`
	Text         string  `json:"text"`
	TextPosition string  `json:"text_position"` // "bottom_safe" | "top" | "center"
	FontSize     int     `json:"font_size"`
	TextColor    string  `json:"text_color"`
	CRF          int     `json:"crf"`
	Preset       string  `json:"preset"`   // ffmpeg x264/gpu preset, default "veryfast"
	Encoder      string  `json:"encoder"`  // "libx264" / "h264" (default), "h264_nvenc", "h264_qsv", "h264_amf"
	HWAccel      string  `json:"hw_accel"` // "auto" | "nvenc" | "qsv" | "amf" | "cpu"
	Threads      int     `json:"threads"`  // 0 = auto, 1..16
}

type VideoMeta struct {
	Width           int     `json:"width"`
	Height          int     `json:"height"`
	DurationMS      int64   `json:"duration_ms"`
	FPS             float64 `json:"fps"`
	VBitrate        int     `json:"vbitrate"`
	ABitrate        int     `json:"abitrate"`
	VideoCodec      string  `json:"video_codec"`
	HasAudio        bool    `json:"has_audio"`
	FileSize        int64   `json:"file_size"`
	MD5             string  `json:"md5,omitempty"`
	SHA256          string  `json:"sha256,omitempty"`
	ResolvedEncoder string  `json:"resolved_encoder,omitempty"`
}

var (
	reHexColor       = regexp.MustCompile(`^(#|0x)[0-9a-fA-F]{6}$`)
	allowedColors    = map[string]bool{"white": true, "black": true, "yellow": true, "red": true, "orange": true, "green": true, "blue": true, "cyan": true, "pink": true, "gold": true}
	allowedX264Prest = map[string]bool{"ultrafast": true, "superfast": true, "veryfast": true, "faster": true, "fast": true, "medium": true, "slow": true}
)

func clampFloat(v, lo, hi float64) float64 {
	if v < lo {
		return lo
	}
	if v > hi {
		return hi
	}
	return v
}

func clampEvenInt(v, lo, hi, fallback int) int {
	if v <= 0 {
		v = fallback
	}
	if v < lo {
		v = lo
	}
	if v > hi {
		v = hi
	}
	return v &^ 1
}

func sanitizeTextColor(raw string) string {
	s := strings.TrimSpace(raw)
	if allowedColors[strings.ToLower(s)] {
		return strings.ToLower(s)
	}
	if reHexColor.MatchString(s) {
		return s
	}
	return "white"
}

func sanitizeFFmpegPreset(raw string) string {
	s := strings.ToLower(strings.TrimSpace(raw))
	if allowedX264Prest[s] {
		return s
	}
	return "veryfast"
}

// buildAtempoChain splits any positive tempo factor into valid FFmpeg atempo stages ([0.5 .. 2.0]).
func buildAtempoChain(tempo float64) []string {
	tempo = clampFloat(tempo, 0.25, 4.0)
	var chain []string
	for tempo > 2.0 {
		chain = append(chain, "atempo=2.0000")
		tempo /= 2.0
	}
	for tempo < 0.5 {
		chain = append(chain, "atempo=0.5000")
		tempo /= 0.5
	}
	if math.Abs(tempo-1.0) > 0.002 {
		chain = append(chain, fmt.Sprintf("atempo=%.4f", tempo))
	}
	return chain
}

// ProbeVideoMeta uses ffprobe to read width, height, duration_ms, fps, vbitrate, abitrate, codec, and audio presence.
// Returns an error if ffprobe fails or no valid video stream is found (still returning safe defaults in meta).
func ProbeVideoMeta(ctx context.Context, mp4Path string) (VideoMeta, error) {
	meta := VideoMeta{Width: 1080, Height: 1920, DurationMS: 10000, FPS: 30, VBitrate: 1161000, ABitrate: 128000, HasAudio: true}
	if info, err := os.Stat(mp4Path); err == nil {
		meta.FileSize = info.Size()
	}
	ffprobeBin := ResolveFFprobePath()
	if ffprobeBin == "" {
		return meta, fmt.Errorf("ffprobe unavailable: not found in managed bin or PATH")
	}
	cmd := exec.CommandContext(ctx, ffprobeBin,
		"-v", "error",
		"-show_entries", "stream=codec_type,codec_name,width,height,avg_frame_rate,r_frame_rate,bit_rate:format=duration,size,bit_rate",
		"-of", "json",
		mp4Path,
	)
	applyHiddenProcess(cmd)
	out, err := cmd.Output()
	if err != nil {
		return meta, fmt.Errorf("ffprobe failed: %w", err)
	}
	var parsed struct {
		Streams []struct {
			CodecType    string `json:"codec_type"`
			CodecName    string `json:"codec_name"`
			Width        int    `json:"width"`
			Height       int    `json:"height"`
			AvgFrameRate string `json:"avg_frame_rate"`
			RFrameRate   string `json:"r_frame_rate"`
			BitRate      string `json:"bit_rate"`
		} `json:"streams"`
		Format struct {
			Duration string `json:"duration"`
			Size     string `json:"size"`
			BitRate  string `json:"bit_rate"`
		} `json:"format"`
	}
	if err := json.Unmarshal(out, &parsed); err != nil {
		return meta, fmt.Errorf("ffprobe parse failed: %w", err)
	}
	meta.HasAudio = false
	meta.VBitrate = 0
	meta.ABitrate = 0
	foundVideo := false
	parseFR := func(fr string) float64 {
		parts := strings.Split(strings.TrimSpace(fr), "/")
		if len(parts) == 2 {
			num, e1 := strconv.ParseFloat(parts[0], 64)
			den, e2 := strconv.ParseFloat(parts[1], 64)
			if e1 == nil && e2 == nil && den > 0 && num > 0 {
				return math.Round((num/den)*100) / 100
			}
		} else if f, err := strconv.ParseFloat(strings.TrimSpace(fr), 64); err == nil && f > 0 {
			return math.Round(f*100) / 100
		}
		return 0
	}
	for _, st := range parsed.Streams {
		if st.CodecType == "video" && st.Width > 0 && st.Height > 0 {
			foundVideo = true
			meta.Width = st.Width
			meta.Height = st.Height
			meta.VideoCodec = st.CodecName
			// Prefer avg_frame_rate over r_frame_rate (`06_vod_reportupload.py`)
			if fps := parseFR(st.AvgFrameRate); fps > 0 {
				meta.FPS = fps
			} else if fps := parseFR(st.RFrameRate); fps > 0 {
				meta.FPS = fps
			}
			if br, err := strconv.Atoi(strings.TrimSpace(st.BitRate)); err == nil && br > 0 {
				meta.VBitrate = br
			}
		} else if st.CodecType == "audio" {
			meta.HasAudio = true
			if br, err := strconv.Atoi(strings.TrimSpace(st.BitRate)); err == nil && br > 0 {
				meta.ABitrate = br
			}
		}
	}
	if d, err := strconv.ParseFloat(strings.TrimSpace(parsed.Format.Duration), 64); err == nil && d > 0 {
		meta.DurationMS = int64(math.Round(d * 1000))
	}
	if sz, err := strconv.ParseInt(strings.TrimSpace(parsed.Format.Size), 10, 64); err == nil && sz > 0 {
		meta.FileSize = sz
	}
	if meta.ABitrate <= 0 {
		meta.ABitrate = 128000
	}
	if meta.VBitrate <= 0 {
		if fmtBR, err := strconv.Atoi(strings.TrimSpace(parsed.Format.BitRate)); err == nil && fmtBR > 0 {
			vbr := fmtBR - meta.ABitrate
			if vbr > 100000 {
				meta.VBitrate = vbr
			} else {
				meta.VBitrate = fmtBR
			}
		} else if meta.FileSize > 0 && meta.DurationMS > 0 {
			meta.VBitrate = int(float64(meta.FileSize*8) / (float64(meta.DurationMS) / 1000.0))
		}
		if meta.VBitrate <= 0 {
			meta.VBitrate = 1161000
		}
	}
	if !foundVideo {
		return meta, fmt.Errorf("no valid video stream found")
	}
	return meta, nil
}

func findVietnameseFont() string {
	candidates := []string{
		`C:\Windows\Fonts\segoeui.ttf`,
		`C:\Windows\Fonts\arial.ttf`,
		`C:\Windows\Fonts\tahoma.ttf`,
		`/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf`,
		`/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf`,
	}
	for _, c := range candidates {
		if _, err := os.Stat(c); err == nil {
			return c
		}
	}
	return ""
}

func escapeFFmpegFilterPath(p string) string {
	s := filepath.ToSlash(p)
	s = strings.ReplaceAll(s, `\`, `\\`)
	s = strings.ReplaceAll(s, ":", `\:`)
	s = strings.ReplaceAll(s, "'", `'\\\''`)
	return s
}

// BuildMixFFmpegArgs builds full V1-parity FFmpeg arguments (matching src/backend/render_engine.py).
// Returns (args, tempTextFilePathToCleanup, error).
func BuildMixFFmpegArgs(inputPath, outputPath string, srcMeta VideoMeta, opt MixOptions) ([]string, string, error) {
	androidClean := true
	if opt.AndroidClean != nil {
		androidClean = *opt.AndroidClean
	}
	flipH := opt.FlipH || opt.Mirror
	speed := opt.Speed
	if speed <= 0 {
		speed = 1.0
	}
	speed = clampFloat(speed, 0.5, 2.0)

	// Normalize zoom: accept V1 `crop_zoom` (0..15 percent) or V2 `zoom` (>1.0 multiplier).
	cropZoomPct := opt.CropZoom
	if cropZoomPct <= 0 && opt.Zoom > 1.001 {
		cropZoomPct = (1.0 - 1.0/opt.Zoom) * 100.0
	}
	cropZoomPct = clampFloat(cropZoomPct, 0, 25)

	startSec := opt.Start
	if startSec <= 0 && opt.TrimStart > 0 {
		startSec = opt.TrimStart
	}
	if startSec < 0 {
		startSec = 0
	}
	trimEnd := opt.TrimEnd
	if trimEnd < 0 {
		trimEnd = 0
	}

	// Short-video protection (matches V1 render_engine.py:275-280).
	srcDurSec := float64(srcMeta.DurationMS) / 1000.0
	var inputDuration float64
	if opt.Duration > 0 {
		inputDuration = opt.Duration
	} else if srcDurSec > 0 && (startSec > 0 || trimEnd > 0) {
		if startSec+trimEnd >= srcDurSec-0.5 {
			maxTrim := math.Max(0, (srcDurSec-0.6)*0.4)
			if startSec > maxTrim {
				startSec = math.Round(maxTrim*100) / 100
			}
			if trimEnd > maxTrim {
				trimEnd = math.Round(maxTrim*100) / 100
			}
		}
		if trimEnd > 0 && srcDurSec-startSec-trimEnd > 0.3 {
			inputDuration = srcDurSec - startSec - trimEnd
		}
	}

	width := clampEvenInt(opt.Width, 240, 2160, 1080)
	height := clampEvenInt(opt.Height, 240, 2160, 1920)
	fps := opt.FPS
	if fps <= 0 {
		fps = 30
	} else if fps < 15 {
		fps = 15
	} else if fps > 60 {
		fps = 60
	}
	fit := strings.ToLower(strings.TrimSpace(opt.Fit))
	if fit != "contain" {
		fit = "cover" // V1 default: fill 9:16 frame cleanly without black bars
	}

	contrast := opt.Contrast
	if contrast <= 0 {
		contrast = 1.0
	}
	contrast = clampFloat(contrast, 0.5, 2.0)
	saturation := opt.Saturation
	if saturation <= 0 {
		saturation = 1.0
	}
	saturation = clampFloat(saturation, 0.0, 3.0)
	brightness := clampFloat(opt.Brightness, -0.5, 0.5)
	sharpen := clampFloat(opt.Sharpen, 0.0, 1.5)

	pitch := opt.AudioPitch
	if pitch <= 0 {
		pitch = 1.0
	}
	pitch = clampFloat(pitch, 0.85, 1.15)
	volume := opt.Volume
	if volume <= 0 {
		volume = 1.0
	}
	volume = clampFloat(volume, 0.05, 3.0)

	crf := opt.CRF
	if crf <= 0 {
		crf = 23
	} else if crf < 14 {
		crf = 14
	} else if crf > 35 {
		crf = 35
	}
	preset := sanitizeFFmpegPreset(opt.Preset)
	enc := strings.ToLower(strings.TrimSpace(opt.Encoder))
	hwAccel := strings.ToLower(strings.TrimSpace(opt.HWAccel))
	targetEnc := "libx264"
	switch enc {
	case "hevc", "libx265":
		targetEnc = "libx265"
	case "h264_nvenc", "nvenc":
		targetEnc = "h264_nvenc"
	case "h264_qsv", "qsv":
		targetEnc = "h264_qsv"
	case "h264_amf", "amf":
		targetEnc = "h264_amf"
	default:
		switch hwAccel {
		case "nvenc":
			targetEnc = "h264_nvenc"
		case "qsv":
			targetEnc = "h264_qsv"
		case "amf":
			targetEnc = "h264_amf"
		default:
			targetEnc = "libx264"
		}
	}
	threads := opt.Threads
	if threads < 0 {
		threads = 0
	} else if threads > 16 {
		threads = 16
	}

	// 1. Video filter chain (exact V1 order: setsar -> crop_zoom -> scale/fit -> flip -> eq -> unsharp -> setpts -> drawtext -> format)
	vFilters := []string{"setsar=1"}
	if cropZoomPct > 0.01 {
		z := cropZoomPct / 100.0
		vFilters = append(vFilters, fmt.Sprintf("crop=trunc(iw*%.4f/2)*2:trunc(ih*%.4f/2)*2:iw*%.4f:ih*%.4f", 1.0-z, 1.0-z, z/2.0, z/2.0))
	}
	if fit == "cover" {
		vFilters = append(vFilters, fmt.Sprintf("scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d", width, height, width, height))
	} else {
		vFilters = append(vFilters, fmt.Sprintf("scale=%d:%d:force_original_aspect_ratio=decrease,pad=%d:%d:(ow-iw)/2:(oh-ih)/2", width, height, width, height))
	}
	if flipH {
		vFilters = append(vFilters, "hflip")
	}
	if opt.FlipV {
		vFilters = append(vFilters, "vflip")
	}
	if math.Abs(brightness) > 0.001 || math.Abs(contrast-1.0) > 0.001 || math.Abs(saturation-1.0) > 0.001 {
		vFilters = append(vFilters, fmt.Sprintf("eq=brightness=%.3f:contrast=%.3f:saturation=%.3f", brightness, contrast, saturation))
	}
	if sharpen > 0.01 {
		vFilters = append(vFilters, fmt.Sprintf("unsharp=5:5:%.2f:5:5:0.0", sharpen))
	}
	if math.Abs(speed-1.0) > 0.002 {
		vFilters = append(vFilters, fmt.Sprintf("setpts=%.6f*PTS", 1.0/speed))
	}

	var tempTextFile string
	if txt := strings.TrimSpace(opt.Text); txt != "" {
		f, err := os.CreateTemp("", "svs_drawtext_*.txt")
		if err == nil {
			_, _ = f.WriteString(txt)
			_ = f.Close()
			tempTextFile = f.Name()
			fontSize := opt.FontSize
			if fontSize <= 0 {
				if width <= 720 {
					fontSize = 30
				} else {
					fontSize = 36
				}
			} else if fontSize < 12 {
				fontSize = 12
			} else if fontSize > 120 {
				fontSize = 120
			}
			textColor := sanitizeTextColor(opt.TextColor)
			yExpr := "h*0.72"
			switch strings.ToLower(strings.TrimSpace(opt.TextPosition)) {
			case "top":
				yExpr = "h*0.16"
			case "center":
				yExpr = "(h-text_h)/2"
			}
			// expansion=none prevents %{...} expression injection inside user text files.
			dt := fmt.Sprintf("drawtext=textfile='%s':expansion=none:fontsize=%d:fontcolor=%s:borderw=2:bordercolor=black:x=(w-text_w)/2:y=%s",
				escapeFFmpegFilterPath(tempTextFile), fontSize, textColor, yExpr)
			if fontPath := findVietnameseFont(); fontPath != "" {
				dt += fmt.Sprintf(":fontfile='%s'", escapeFFmpegFilterPath(fontPath))
			}
			vFilters = append(vFilters, dt)
		}
	}
	vFilters = append(vFilters, "format=yuv420p")

	// Place BOTH -ss and -t BEFORE -i so trim_end trims the exact source duration before setpts/atempo speed scaling!
	args := []string{"-y"}
	if startSec > 0.001 {
		args = append(args, "-ss", fmt.Sprintf("%.3f", startSec))
	}
	if inputDuration > 0.1 {
		args = append(args, "-t", fmt.Sprintf("%.3f", inputDuration))
	}
	args = append(args, "-i", inputPath)
	args = append(args, "-vf", strings.Join(vFilters, ","))

	// 2. Audio filter chain (fixes 48kHz TikTok AAC pitch desync by normalizing to 44100 FIRST and chaining atempo!)
	if opt.Mute || !srcMeta.HasAudio {
		args = append(args, "-an")
	} else {
		var aFilters []string
		if math.Abs(pitch-1.0) > 0.002 {
			targetRate := int(math.Round(44100.0 * pitch))
			aFilters = append(aFilters, fmt.Sprintf("aresample=44100,asetrate=%d,aresample=44100", targetRate))
			aFilters = append(aFilters, buildAtempoChain(speed/pitch)...)
		} else if math.Abs(speed-1.0) > 0.002 {
			aFilters = append(aFilters, buildAtempoChain(speed)...)
		}
		if math.Abs(volume-1.0) > 0.01 {
			aFilters = append(aFilters, fmt.Sprintf("volume=%.3f", volume))
		}
		if len(aFilters) > 0 {
			args = append(args, "-af", strings.Join(aFilters, ","))
		}
	}

	// 3. Video/Audio codec & Android-clean metadata stripping
	maxrate, bufsize := "4500k", "9000k"
	if width <= 720 {
		maxrate, bufsize = "2500k", "5000k"
	}
	if androidClean {
		args = append(args, "-map_metadata", "-1", "-map_chapters", "-1", "-fflags", "+bitexact")
	}
	if threads > 0 {
		args = append(args, "-threads", strconv.Itoa(threads))
	}
	switch targetEnc {
	case "libx265":
		args = append(args,
			"-c:v", "libx265",
			"-preset", preset,
			"-crf", strconv.Itoa(crf),
			"-pix_fmt", "yuv420p",
			"-maxrate", maxrate,
			"-bufsize", bufsize,
			"-r", strconv.Itoa(fps),
			"-g", strconv.Itoa(fps*10),
		)
		if androidClean {
			args = append(args, "-bsf:v", "filter_units=remove_types=39|40")
		}
	case "h264_nvenc":
		nvPreset := "p3"
		switch preset {
		case "ultrafast":
			nvPreset = "p1"
		case "superfast":
			nvPreset = "p2"
		case "veryfast":
			nvPreset = "p3"
		case "faster", "fast":
			nvPreset = "p4"
		case "medium", "slow":
			nvPreset = "p5"
		}
		args = append(args,
			"-c:v", "h264_nvenc",
			"-preset", nvPreset,
			"-rc", "vbr",
			"-cq", strconv.Itoa(crf),
			"-b:v", "0",
			"-pix_fmt", "yuv420p",
			"-maxrate", maxrate,
			"-bufsize", bufsize,
			"-profile:v", "high",
			"-level:v", "4.0",
			"-r", strconv.Itoa(fps),
			"-g", strconv.Itoa(fps*10),
		)
		if androidClean {
			args = append(args, "-bf", "0", "-bsf:v", "filter_units=remove_types=6")
		}
	case "h264_qsv":
		qsvPreset := preset
		if qsvPreset == "ultrafast" || qsvPreset == "superfast" {
			qsvPreset = "veryfast"
		}
		args = append(args,
			"-c:v", "h264_qsv",
			"-preset", qsvPreset,
			"-global_quality", strconv.Itoa(crf),
			"-pix_fmt", "yuv420p",
			"-maxrate", maxrate,
			"-bufsize", bufsize,
			"-profile:v", "high",
			"-r", strconv.Itoa(fps),
			"-g", strconv.Itoa(fps*10),
		)
		if androidClean {
			args = append(args, "-bf", "0", "-bsf:v", "filter_units=remove_types=6")
		}
	case "h264_amf":
		amfQuality := "speed"
		if preset == "faster" || preset == "fast" || preset == "medium" {
			amfQuality = "balanced"
		} else if preset == "slow" {
			amfQuality = "quality"
		}
		args = append(args,
			"-c:v", "h264_amf",
			"-quality", amfQuality,
			"-rc", "cqp",
			"-qp_i", strconv.Itoa(crf),
			"-qp_p", strconv.Itoa(crf),
			"-pix_fmt", "yuv420p",
			"-maxrate", maxrate,
			"-bufsize", bufsize,
			"-profile:v", "high",
			"-r", strconv.Itoa(fps),
			"-g", strconv.Itoa(fps*10),
		)
		if androidClean {
			args = append(args, "-bsf:v", "filter_units=remove_types=6")
		}
	default:
		args = append(args,
			"-c:v", "libx264",
			"-preset", preset,
			"-crf", strconv.Itoa(crf),
			"-pix_fmt", "yuv420p",
			"-maxrate", maxrate,
			"-bufsize", bufsize,
			"-profile:v", "high",
			"-level:v", "4.0",
			"-r", strconv.Itoa(fps),
			"-g", strconv.Itoa(fps*10),
		)
		if androidClean {
			args = append(args, "-bf", "0", "-bsf:v", "filter_units=remove_types=6")
		}
	}

	if !opt.Mute && srcMeta.HasAudio {
		args = append(args, "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "128k")
	}
	args = append(args, "-movflags", "+faststart", outputPath)
	return args, tempTextFile, nil
}

// BuildAndroidCleanFFmpegArgs kept for backward compatibility with unit tests.
func BuildAndroidCleanFFmpegArgs(inputPath, outputPath string, opt MixOptions) []string {
	args, tmpTxt, _ := BuildMixFFmpegArgs(inputPath, outputPath, VideoMeta{Width: 1080, Height: 1920, DurationMS: 15000, HasAudio: true}, opt)
	if tmpTxt != "" {
		_ = os.Remove(tmpTxt)
	}
	return args
}

type cappedTailBuffer struct {
	limit int
	buf   []byte
}

func (c *cappedTailBuffer) Write(p []byte) (int, error) {
	if c.limit <= 0 {
		return len(p), nil
	}
	if len(p) >= c.limit {
		c.buf = append(c.buf[:0], p[len(p)-c.limit:]...)
		return len(p), nil
	}
	total := len(c.buf) + len(p)
	if total > c.limit {
		drop := total - c.limit
		c.buf = append(c.buf[drop:], p...)
	} else {
		c.buf = append(c.buf, p...)
	}
	return len(p), nil
}

func (c *cappedTailBuffer) Bytes() []byte {
	return c.buf
}

func runCmdWithCappedOutput(cmd *exec.Cmd, limit int) ([]byte, error) {
	tb := &cappedTailBuffer{limit: limit}
	cmd.Stdout = tb
	cmd.Stderr = tb
	err := cmd.Run()
	return tb.Bytes(), err
}

// RunMix executes FFmpeg atomically (.partial.mp4 -> rename), probes the result, and hashes SHA256/MD5.
func RunMix(ctx context.Context, srcPath, dstPath string, opt MixOptions) (*VideoMeta, error) {
	ffmpegBin, err := resolveOrInstallTool(ctx, "ffmpeg")
	if err != nil {
		return nil, fmt.Errorf("ffmpeg unavailable: %w", err)
	}
	srcMeta, err := ProbeVideoMeta(ctx, srcPath)
	if err != nil {
		return nil, fmt.Errorf("probe source video failed: %w", err)
	}
	baseName := strings.TrimSuffix(filepath.Base(dstPath), ".mp4")
	tmpF, err := os.CreateTemp(filepath.Dir(dstPath), baseName+"_*.partial.mp4")
	if err != nil {
		return nil, fmt.Errorf("create partial mix file failed: %w", err)
	}
	partialPath := tmpF.Name()
	_ = tmpF.Close()
	defer os.Remove(partialPath)

	effectiveOpt := opt
	encLower := strings.ToLower(strings.TrimSpace(opt.Encoder))
	usedEncoder := "libx264"
	if encLower == "hevc" || encLower == "libx265" {
		usedEncoder = "libx265"
	} else {
		usedEncoder = ResolvePreferredH264Encoder(ctx, opt.HWAccel)
		effectiveOpt.Encoder = usedEncoder
	}

	runOnce := func(runOpt MixOptions) ([]byte, error) {
		args, tmpTxt, buildErr := BuildMixFFmpegArgs(srcPath, partialPath, srcMeta, runOpt)
		if tmpTxt != "" {
			defer os.Remove(tmpTxt)
		}
		if buildErr != nil {
			return nil, buildErr
		}
		cmd := exec.CommandContext(ctx, ffmpegBin, args...)
		applyHiddenProcess(cmd)
		return runCmdWithCappedOutput(cmd, 64<<10)
	}

	if out, err := runOnce(effectiveOpt); err != nil {
		_ = os.Remove(partialPath)
		if usedEncoder != "libx264" && usedEncoder != "libx265" && ctx.Err() == nil {
			log.Printf("[ShopeeVideo] GPU encode (%s) thất bại, tự động chuyển về CPU libx264...", usedEncoder)
			fallbackOpt := opt
			fallbackOpt.Encoder = "libx264"
			fallbackOpt.HWAccel = "cpu"
			usedEncoder = "libx264"
			if out2, err2 := runOnce(fallbackOpt); err2 != nil {
				_ = os.Remove(partialPath)
				msg := string(out2)
				if len(msg) > 500 {
					msg = msg[len(msg)-500:]
				}
				return nil, fmt.Errorf("ffmpeg mix failed (cpu fallback): %w (%s)", err2, strings.TrimSpace(msg))
			}
		} else {
			msg := string(out)
			if len(msg) > 500 {
				msg = msg[len(msg)-500:]
			}
			return nil, fmt.Errorf("ffmpeg mix failed: %w (%s)", err, strings.TrimSpace(msg))
		}
	}

	if err := os.Rename(partialPath, dstPath); err != nil {
		_ = os.Remove(partialPath)
		return nil, err
	}

	meta, err := ProbeVideoMeta(ctx, dstPath)
	if err != nil {
		return nil, fmt.Errorf("probe mixed output failed: %w", err)
	}
	meta.ResolvedEncoder = usedEncoder
	if f, err := os.Open(dstPath); err == nil {
		hMD5 := md5.New()
		hSHA := sha256.New()
		n, _ := io.Copy(io.MultiWriter(hMD5, hSHA), f)
		_ = f.Close()
		meta.FileSize = n
		meta.MD5 = hex.EncodeToString(hMD5.Sum(nil))
		meta.SHA256 = hex.EncodeToString(hSHA.Sum(nil))
	}
	return &meta, nil
}

// MutateMP4FreeBox copies srcPath to dstPath and appends a valid random 16..32 byte
// ISO BMFF `free` atom so the file's MD5 changes cleanly without breaking playback.
func MutateMP4FreeBox(srcPath, dstPath string) (md5Hex string, size int64, err error) {
	in, err := os.Open(srcPath)
	if err != nil {
		return "", 0, err
	}
	defer in.Close()

	out, err := os.Create(dstPath)
	if err != nil {
		return "", 0, err
	}

	cleanup := func(e error) (string, int64, error) {
		_ = out.Close()
		_ = os.Remove(dstPath)
		return "", 0, e
	}

	h := md5.New()
	mw := io.MultiWriter(out, h)
	n, err := io.Copy(mw, in)
	if err != nil {
		return cleanup(err)
	}

	var rndLenByte [1]byte
	_, _ = rand.Read(rndLenByte[:])
	payloadLen := 16 + int(rndLenByte[0]%17)
	boxSize := uint32(8 + payloadLen)

	box := make([]byte, boxSize)
	binary.BigEndian.PutUint32(box[0:4], boxSize)
	copy(box[4:8], "free")
	_, _ = rand.Read(box[8:])

	wn, err := mw.Write(box)
	if err != nil {
		return cleanup(err)
	}
	if err := out.Close(); err != nil {
		_ = os.Remove(dstPath)
		return "", 0, err
	}
	return hex.EncodeToString(h.Sum(nil)), n + int64(wn), nil
}

func ExtractCoverJPEG(ctx context.Context, mp4Path, outJPG string) error {
	ffmpegBin, err := resolveOrInstallTool(ctx, "ffmpeg")
	if err != nil {
		return fmt.Errorf("ffmpeg unavailable: %w", err)
	}
	cmd := exec.CommandContext(ctx, ffmpegBin, "-y", "-ss", "00:00:00.8", "-i", mp4Path, "-vframes", "1", "-q:v", "2", outJPG)
	applyHiddenProcess(cmd)
	if err := cmd.Run(); err == nil {
		if st, serr := os.Stat(outJPG); serr == nil && st.Size() > 100 {
			return nil
		}
	}
	cmd2 := exec.CommandContext(ctx, ffmpegBin, "-y", "-ss", "00:00:00.0", "-i", mp4Path, "-vframes", "1", "-q:v", "2", outJPG)
	applyHiddenProcess(cmd2)
	if out, err := runCmdWithCappedOutput(cmd2, 32<<10); err != nil {
		return fmt.Errorf("ffmpeg extract cover failed: %w (%s)", err, string(out))
	}
	return nil
}

func ExtractThumbnailJPEG(ctx context.Context, mp4Path, outJPG string) error {
	ffmpegBin, err := resolveOrInstallTool(ctx, "ffmpeg")
	if err != nil {
		return fmt.Errorf("ffmpeg unavailable: %w", err)
	}
	cmd := exec.CommandContext(ctx, ffmpegBin, "-y", "-ss", "0.5", "-i", mp4Path, "-frames:v", "1", "-vf", "scale=240:-2", "-q:v", "4", outJPG)
	applyHiddenProcess(cmd)
	if err := cmd.Run(); err == nil {
		if st, serr := os.Stat(outJPG); serr == nil && st.Size() > 100 {
			return nil
		}
	}
	cmd2 := exec.CommandContext(ctx, ffmpegBin, "-y", "-ss", "0.0", "-i", mp4Path, "-frames:v", "1", "-vf", "scale=240:-2", "-q:v", "4", outJPG)
	applyHiddenProcess(cmd2)
	if out, err := runCmdWithCappedOutput(cmd2, 32<<10); err != nil {
		return fmt.Errorf("ffmpeg extract thumb failed: %w (%s)", err, string(out))
	}
	return nil
}

func ExtractFrameJPEG(ctx context.Context, mp4Path string, sec float64, outJPG string) error {
	if math.IsNaN(sec) || math.IsInf(sec, 0) {
		return fmt.Errorf("invalid_time_param")
	}
	if sec < 0 {
		sec = 0
	}
	ffmpegBin, err := resolveOrInstallTool(ctx, "ffmpeg")
	if err != nil {
		return fmt.Errorf("ffmpeg unavailable: %w", err)
	}
	cmd := exec.CommandContext(ctx, ffmpegBin, "-y", "-ss", fmt.Sprintf("%.3f", sec), "-i", mp4Path, "-frames:v", "1", "-q:v", "2", outJPG)
	applyHiddenProcess(cmd)
	if out, err := runCmdWithCappedOutput(cmd, 32<<10); err != nil {
		return fmt.Errorf("ffmpeg extract frame failed: %w (%s)", err, string(out))
	}
	return nil
}

func CheckFFmpegTools() (ffmpegOK bool, ffmpegPath string, ffprobeOK bool) {
	if p := ResolveFFmpegPath(); p != "" {
		ffmpegOK = true
		ffmpegPath = p
	}
	if p := ResolveFFprobePath(); p != "" {
		ffprobeOK = true
	}
	_ = runtime.GOOS
	return
}
