// One-boot, motor-inhibited inference test. No partition writes or app confirmation.
#include <algorithm>
#include <cstdio>
#include <cstring>
#include <string>
#include "driver/gpio.h"
#include "driver/usb_serial_jtag.h"
#include "esp_ota_ops.h"
#include "esp_timer.h"
#include "esp_psram.h"
#if !CONFIG_SPIRAM_MODE_QUAD || !CONFIG_SPIRAM_SPEED_80M || !CONFIG_SPIRAM_MEMTEST || !CONFIG_SPIRAM_BOOT_INIT
#error "CoreS3 requires 80 MHz quad PSRAM with boot memory test"
#endif
static_assert(CONFIG_SPIRAM_CLK_IO == 30 && CONFIG_SPIRAM_CS_IO == 26);

#include "esp_log.h"
#include "mbedtls/sha256.h"
#include "human_face_detect.hpp"
#include "human_face_recognition.hpp"
#include "coco_detect.hpp"
#include "test_set.hpp"

namespace {
constexpr int kSize = 320 * 240 * 3, kChunk = 11520;
static_assert(kSize == 20 * kChunk);
[[noreturn]] void finish() {
    // Deliberately leave PENDING_VERIFY intact. Installed bootloader reselects v34.
    esp_restart();
}
void send(const std::string &msg) {
    if (usb_serial_jtag_write_bytes(msg.data(), msg.size(), pdMS_TO_TICKS(1500)) != (int)msg.size()) finish();
}
void fail(const char *reason) {
    send(std::string("VD38 ERR ") + reason + "\n");
    vTaskDelay(pdMS_TO_TICKS(200));
    finish();
}
// Deadline does not depend on how many stale bytes are received from the host.
bool wait_word(const std::string &word, const std::string &prompt, int wait_ms) {
    const auto until = esp_timer_get_time() + 1000LL * wait_ms;
    int64_t next = 0;
    size_t matched = 0;
    while (esp_timer_get_time() < until) {
        auto now = esp_timer_get_time();
        if (now >= next) {
            send(prompt);
            next = now + 1200000;
        }
        char c;
        if (usb_serial_jtag_read_bytes(&c, 1, pdMS_TO_TICKS(100)) != 1) continue;
        matched = c == word[matched] ? matched + 1 : size_t(c == word.front());
        if (matched == word.size()) return true;
    }
    return false;
}
void receive(int id, uint8_t *rgb) {
    for (int off = 0; off < kSize; off += kChunk) {
        int got = 0;
        auto end = esp_timer_get_time() + 5000000;
        int64_t next = 0;
        while (got < kChunk) {
            auto now = esp_timer_get_time();
            if (now >= end) fail("rx");
            if (now >= next) {
                send("VD38 GET " + std::to_string(id) + " " + std::to_string(off + got) + "\n");
                next = now + 1200000;
            }
            int n = usb_serial_jtag_read_bytes(rgb + off + got, kChunk - got, pdMS_TO_TICKS(100));
            if (n > 0) {
                got += n;
                next = esp_timer_get_time() + 1200000;
            }
        }
    }
    unsigned char sum[32];
    if (mbedtls_sha256(rgb, kSize, sum, 0) != 0 || memcmp(sum, hashes[id], 32)) fail("sha256");
}
void measure(int id, dl::image::img_t &img, dl::detect::Detect &model, HumanFaceFeat *feature) {
    const auto start = esp_timer_get_time();
    auto &boxes = model.run(img);
    const auto detected = esp_timer_get_time();
    dl::TensorBase *vec = nullptr;
    if (feature && !boxes.empty()) {
        auto best = std::max_element(boxes.begin(), boxes.end(), [](auto &a, auto &b){
            return a.box_area() < b.box_area();
        });
        if (best->keypoint.size() != 10) fail("landmarks");
        vec = feature->run(img, best->keypoint);
    }
    const auto end = esp_timer_get_time();
    char tmp[192];
    snprintf(tmp, sizeof(tmp), "{\"id\":%d,\"ms\":%.3f,\"detect_ms\":%.3f,\"boxes\":[",
             id, (end-start)/1000., (detected-start)/1000.);
    std::string result(tmp);
    bool first = true;
    for (const auto &b: boxes) {
        snprintf(tmp, sizeof(tmp), "%s[%d,%d,%d,%d,%.7f,%d]", first ? "" : ",",
                 b.box[0], b.box[1], b.box[2], b.box[3], b.score, feature ? -1 : b.category);
        result += tmp;
        first = false;
    }
    result += "],\"feature\":";
    if (vec) {
        result += "[";
        for (int i = 0; i < vec->get_size(); ++i) {
            snprintf(tmp, sizeof(tmp), "%s%.9g", i ? "," : "", ((float*)vec->data)[i]);
            result += tmp;
        }
        result += "]";
    } else result += "null";
    if (!wait_word("ACK " + std::to_string(id) + "\n", "VD38 ROW " + result + "}\n", 6000))
        fail("ack");
}
}

extern "C" void app_main() {
    for (auto p : {GPIO_NUM_8, GPIO_NUM_9, GPIO_NUM_17, GPIO_NUM_18}) {
        ESP_ERROR_CHECK(gpio_set_level(p, 0));
        ESP_ERROR_CHECK(gpio_set_direction(p, GPIO_MODE_OUTPUT));
    }
    puts("VD38 SAFE");
    fflush(stdout);
    esp_log_level_set("*", ESP_LOG_NONE);
    if (xTaskCreate([](void*) {vTaskDelay(pdMS_TO_TICKS(180000)); finish();},
                    "return_v34", 4096, nullptr, 19, nullptr) != pdPASS) finish();
    // IDF driver routes the internal USB PHY to Serial/JTAG and enables its pads.
    usb_serial_jtag_driver_config_t cfg = {.tx_buffer_size = 16384, .rx_buffer_size = 24576};
    if (usb_serial_jtag_driver_install(&cfg) != ESP_OK) {
        puts("VD38 ERR driver");
        fflush(stdout);
        vTaskDelay(pdMS_TO_TICKS(250));
        finish();
    }
    send("VD38 DRIVER\n");
    esp_ota_img_states_t state;
    if (esp_ota_get_state_partition(esp_ota_get_running_partition(), &state) != ESP_OK) fail("partition");
    if (state != ESP_OTA_IMG_PENDING_VERIFY) fail("trial");
    send("VD38 TRIAL\n");
    send("VD38 QUAD80\n");
    if (!esp_psram_is_initialized()) fail("psram-init");
    if (esp_psram_get_size() < 8*1024*1024) fail("psram-size");
    send("VD38 RAM\n");
    if (*reinterpret_cast<const volatile char *>(buildMark) != 'T') fail("build");
    if (!wait_word("VD38 GO\n", "VD38 READY\n", 40000)) fail("handshake");
    auto rgb = static_cast<uint8_t*>(heap_caps_aligned_alloc(16, kSize, MALLOC_CAP_SPIRAM));
    if (!rgb) fail("rgb");
    dl::image::img_t img{rgb, 320, 240, dl::image::DL_IMAGE_PIX_TYPE_RGB888};
    {
        HumanFaceDetect face(HumanFaceDetect::MSRMNP_S8_V1, false);
        HumanFaceFeat feat(HumanFaceFeat::MFN_S8_V1, false);
        for (int i = 0; i < 18; ++i) {
            receive(i, rgb);
            if (!i) {
                auto &res = face.run(img);
                if (!res.empty()) feat.run(img, res.front().keypoint);
            }
            measure(i, img, face, &feat);
        }
    }
    {
        COCODetect obj(COCODetect::YOLO11N_320_S8_V1, false);
        for (int i = 18; i < 38; ++i) {
            receive(i, rgb);
            if (i == 18) obj.run(img);
            measure(i, img, obj, nullptr);
        }
    }
    send("VD38 END\n");
    vTaskDelay(pdMS_TO_TICKS(500));
    finish();
}
