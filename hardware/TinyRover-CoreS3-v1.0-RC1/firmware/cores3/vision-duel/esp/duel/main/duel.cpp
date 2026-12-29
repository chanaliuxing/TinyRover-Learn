// One-boot, motor-inhibited inference test. No partition writes or app confirmation.
#include <algorithm>
#include <cstdio>
#include <cstring>
#include <string>
#include "driver/gpio.h"
#include "driver/usb_serial_jtag.h"
#include "esp_ota_ops.h"
#include "esp_timer.h"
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
    send(std::string("ERR ") + reason + "\n");
    vTaskDelay(pdMS_TO_TICKS(200));
    finish();
}
void receive(int id, uint8_t *rgb) {
    for (int off = 0; off < kSize; off += kChunk) {
        send("GET " + std::to_string(id) + " " + std::to_string(off) + "\n");
        int got = 0;
        while (got < kChunk) {
            int n = usb_serial_jtag_read_bytes(rgb + off + got, kChunk - got, pdMS_TO_TICKS(5000));
            if (n <= 0) fail("rx");
            got += n;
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
    send(result + "}\n");
}
}

extern "C" void app_main() {
    for (auto p : {GPIO_NUM_8, GPIO_NUM_9, GPIO_NUM_17, GPIO_NUM_18}) {
        ESP_ERROR_CHECK(gpio_set_level(p, 0));
        ESP_ERROR_CHECK(gpio_set_direction(p, GPIO_MODE_OUTPUT));
    }
    esp_ota_img_states_t state;
    if (esp_ota_get_state_partition(esp_ota_get_running_partition(), &state) != ESP_OK ||
        state != ESP_OTA_IMG_PENDING_VERIFY) finish();
    if (xTaskCreate([](void*) {vTaskDelay(pdMS_TO_TICKS(180000)); finish();},
                    "return_v34", 3072, nullptr, 19, nullptr) != pdPASS) finish();
    usb_serial_jtag_driver_config_t cfg = {.tx_buffer_size = 16384, .rx_buffer_size = 24576};
    if (usb_serial_jtag_driver_install(&cfg) != ESP_OK) finish();
    // Include the signed-app build identifier in the image without relaying it to the host.
    if (*reinterpret_cast<const volatile char *>(buildMark) != 'T') finish();
    char c = 0;
    for (int i = 0; i < 100 && c != 'G'; ++i) {
        send("VD36 READY\n");
        usb_serial_jtag_read_bytes(&c, 1, pdMS_TO_TICKS(400));
    }
    if (c != 'G') finish();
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
    send("VD36 END\n");
    vTaskDelay(pdMS_TO_TICKS(500));
    finish();
}
