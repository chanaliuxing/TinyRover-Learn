bool cameraUpright = false;     // left in the picture is left of the rover
int cameraMirror = -1;          // raw GC0308 register 0x14 at start
bool cameraStart() {
  if (!psramFound()) return false;
  camera_config_t c = {};
  c.pin_reset = c.pin_pwdn = c.pin_xclk = -1;
  c.pin_sccb_sda = 12;
  c.pin_sccb_scl = 11;
  c.sccb_i2c_port = -1;
  c.pin_d0 = 39;
  c.pin_d1 = 40;
  c.pin_d2 = 41;
  c.pin_d3 = 42;
  c.pin_d4 = 15;
  c.pin_d5 = 16;
  c.pin_d6 = 48;
  c.pin_d7 = 47;
  c.pin_vsync = 46;
  c.pin_href = 38;
  c.pin_pclk = 45;
  c.xclk_freq_hz = 20000000;
  c.pixel_format = PIXFORMAT_RGB565;
  c.frame_size = FRAMESIZE_QVGA;
#ifdef TINYROVER_FAST_RGB
  c.fb_count = 2;
#else
  // Use on-demand capture for raw RGB565 instead of running the driver continuously.
  c.fb_count = 1;
#endif
  c.fb_location = CAMERA_FB_IN_PSRAM;
  c.grab_mode = CAMERA_GRAB_WHEN_EMPTY;
  M5.In_I2C.release();
  esp_err_t result = esp_camera_init(&c);
  if (result == ESP_OK) {
    // The driver starts the GC0308 with 0x11 here, mirrored: writing reads backwards.
    // Bit 0 is the mirror. V18 demanded exactly 0x10 and reported 0 although the picture
    // was upright. A failed read returns 255 or 0, so neither counts; hello has the raw value.
    sensor_t* s = esp_camera_sensor_get();
    bool written = s && s->set_hmirror && s->set_hmirror(s, 0) == 0;
    cameraMirror = s && s->get_reg ? s->get_reg(s, 0x14, 0xff) : -1;
    cameraUpright = written && cameraMirror > 0 && cameraMirror < 255 && !(cameraMirror & 1);
  }
  // No SCCB changes after this point. Return shared bus to touch and IMU.
  M5.In_I2C.begin();
  return result == ESP_OK;
}
