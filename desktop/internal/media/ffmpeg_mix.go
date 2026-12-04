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
	"runtime"
	"strconv"
	"strings"
)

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
