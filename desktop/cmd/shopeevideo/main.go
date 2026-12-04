package main

import (
	"flag"

	"svs/desktop/internal/app"
)

func main() {
	pairCode := flag.String("pair", "", "Mã ghép nối lấy từ trang Web Shopee Video Studio")
	serverFlag := flag.String("server", "", "Địa chỉ Server (vd: https://shopeevideo.duckdns.org)")
	previewAddr := flag.String("preview-addr", "127.0.0.1:17890", "Cổng xem trước video cục bộ")
	registerURI := flag.Bool("register-uri", true, "Đăng ký giao thức shopeevideo:// trên Windows")
	flag.Parse()

	app.Run(app.Options{
		PairCode:    *pairCode,
		ServerURL:   *serverFlag,
		PreviewAddr: *previewAddr,
		RegisterURI: *registerURI,
		Args:        flag.Args(),
	})
}
