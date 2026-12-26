#pragma once
#include "Common.h"
#include "OtaPolicy.h"
#include "OtaPublic.h"
#include <esp_ota_ops.h>
#include <mbedtls/pk.h>
#include <mbedtls/sha256.h>
#if !defined(CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE) || !defined(CONFIG_APP_ROLLBACK_ENABLE)
#error "OTA requires bootloader rollback and delayed app confirmation"
#endif
#ifndef TINYROVER_RGB_STREAM
#error "Trial acceptance requires RGB capture"
#endif
#define TR_STRINGIFY1(x) #x
#define TR_STRINGIFY(x) TR_STRINGIFY1(x)
#define TR_BUILD_ID "TR-MAC-RGB-OTA:" TR_STRINGIFY(TINYROVER_OTA_VERSION) ":" TR_KEY_ID

// Override Arduino-ESP32 2.0.17's weak early auto-confirmation hook.
extern "C" bool verifyRollbackLater() { return true; }

namespace trUpdate {
constexpr uint32_t version=TINYROVER_OTA_VERSION;
static_assert(version>0,"Invalid OTA version");
std::atomic<bool> trial(false);
// Only a signed, authenticated upload requests shutdown. Trial boots must
// keep capturing so the station can attest new frames. The encoder parks
// between frames, after returning all driver buffers. Uploads always reboot.
std::atomic<bool> parkCamera(false), cameraParked(false);
bool stopCapture() {
  if (!cam) return true;
  parkCamera.store(true);
  const uint32_t start=msNow();
  while (!cameraParked.load()) {
    if (msNow()-start>=3000) return false;
    delay(5);
  }
  // Run on core 1, which also initialized the camera and owns its IRQ.
  return esp_camera_deinit()==ESP_OK;
}
// The short otadata erase on confirmation can also stall capture. Hold
// the single RGB565 buffer in the encoder until Flash is available again.
// Unlike upload shutdown, this leaves the camera and shared I2C bus intact.
std::atomic<bool> pauseForCommit(false), bufferHeld(false);
Health health;  // use only with mux held
uint32_t started;
uint8_t buffer[4096];

bool healthy() {
  const bool wifi=current.load()!=0 && WiFi.isConnected();
  Guard l;
  const uint32_t now=msNow();
  return health.ready(now,current.load(),wifi && gate.linked && now-gate.hb<300 && !gate.moving);
}
void checkTrial(void*) {
  for (;;) {
    delay(100);
    Decision state=decide(msNow()-started,healthy());
    if (state==WAIT) continue;
    if (state==ACCEPT) {
      pauseForCommit.store(true);
      const auto requested=msNow();
      while (!bufferHeld.load() && msNow()-requested<350 && msNow()-started<60000) delay(2);
      if (bufferHeld.load()) delay(12);
      const bool ready=bufferHeld.load() && healthy() && msNow()-started<60000;
      const bool committed=ready && esp_ota_mark_app_valid_cancel_rollback()==ESP_OK;
      pauseForCommit.store(false);
      if (!ready) continue;
      if (committed) {
        trial.store(false);
        otaLocked.store(false);
        vTaskDelete(nullptr);
        return;
      }
    }
    // Bootloader rolls back an unconfirmed image on the next reset.
    // Avoid another application-side Flash write while the camera is live.
    ESP.restart();
  }
}
void bootCheck() {
  esp_ota_img_states_t state;
  if (esp_ota_get_state_partition(esp_ota_get_running_partition(),&state)!=ESP_OK ||
      state!=ESP_OTA_IMG_PENDING_VERIFY) return;
  otaLocked.store(true);
  trial.store(true);
  started=msNow();
  if (xTaskCreatePinnedToCore(checkTrial,"ota_verify",5120,nullptr,4,nullptr,1)!=pdPASS)
    ESP.restart();
}

bool receiveBytes(WiFiClient& c, uint8_t* dest, size_t n, uint32_t start, uint32_t limit) {
  uint32_t last=msNow();
  while (n) {
    if (msNow()-start>=limit || msNow()-last>=4000 || !c.connected()) return false;
    if (!c.available()) { delay(2); continue; }
    int got=c.read(dest,n);
    if (got<=0) return false;
    dest+=got; n-=got; last=msNow();
  }
  return true;
}
bool verify(const uint8_t* header, const uint8_t* sig, size_t len) {
  uint8_t hash[32];
  mbedtls_pk_context pk;
  mbedtls_pk_init(&pk);
  bool ok=!mbedtls_sha256_ret(header,44,hash,0) &&
          !mbedtls_pk_parse_public_key(&pk,otaPublic,sizeof otaPublic) &&
          !mbedtls_pk_verify(&pk,MBEDTLS_MD_SHA256,hash,sizeof hash,sig,len);
  mbedtls_pk_free(&pk);
  return ok;
}
struct Flash {
  WiFiClient& c;
  const esp_partition_t* target;
  const uint8_t* expected;
  uint32_t start;
  esp_ota_handle_t handle;
  bool begin() {
    return esp_ota_begin(target,OTA_WITH_SEQUENTIAL_WRITES,&handle)==ESP_OK;
  }
  bool receive(uint8_t* b,size_t n) { return receiveBytes(c,b,n,start,120000); }
  bool write(uint8_t* b,size_t n) { return esp_ota_write(handle,b,n)==ESP_OK; }
  void abort() { esp_ota_abort(handle); }
  bool finish() { return esp_ota_end(handle)==ESP_OK; }
  bool readback(uint8_t* b,size_t capacity,uint32_t size) {
    uint8_t digest[32];
    mbedtls_sha256_context ctx;
    mbedtls_sha256_init(&ctx);
    bool ok=!mbedtls_sha256_starts_ret(&ctx,0);
    for (uint32_t pos=0; ok && pos<size;) {
      size_t n=size-pos < capacity ? size-pos : capacity;
      ok=esp_partition_read(target,pos,b,n)==ESP_OK && !mbedtls_sha256_update_ret(&ctx,b,n);
      pos+=n;
    }
    ok=ok && !mbedtls_sha256_finish_ret(&ctx,digest) && !memcmp(expected,digest,32);
    mbedtls_sha256_free(&ctx);
    return ok;
  }
  bool activate() { return esp_ota_set_boot_partition(target)==ESP_OK; }
};
void serve(WiFiClient& c) {
  // Client nonce | device hello (magic, version, slot, trial, nonce) | manifest.
  const uint32_t start=msNow();
  uint8_t msg[16+26+44]={},digest[32],proof[32],sig[72],len=0;
  auto header=msg+42;
  auto running=esp_ota_get_running_partition();
  if (!running || !receiveBytes(c,msg,16,start,2000)) return;
  memcpy(msg+16,"TR01",4);
  for (unsigned j=0;j<4;++j) msg[20+j]=version>>(24-8*j);
  msg[24]=running->subtype; msg[25]=trial.load();
  esp_fill_random(msg+26,16);
  if (!mac(msg,42,digest) || c.write(msg+16,26)!=26 || c.write(digest,32)!=32) return;
  if (msg[25] || !receiveBytes(c,header,44,start,6000) ||
      !receiveBytes(c,proof,32,start,6000) || !mac(msg,sizeof msg,digest)) return;
  uint8_t mismatch=0;
  for (int j=0;j<32;++j) mismatch|=proof[j]^digest[j];
  if (mismatch || !receiveBytes(c,&len,1,start,6000) || len<8 || len>sizeof sig ||
      !receiveBytes(c,sig,len,start,6000)) return;
  auto target=esp_ota_get_next_update_partition(nullptr);
  if (!target || running->address==target->address || !accepts(header,version,target->size) ||
      !verify(header,sig,len)) return;
  {
    Guard l;
#ifdef TINYROVER_BODY_CALIBRATION
    if (calibrationPage) return;
#endif
    if (gate.moving || !gate.linked || msNow()-gate.hb>=300 || otaLocked.load()) return;
    otaLocked.store(true);
    gate.stop(msNow(),"ota");
    outputs();
  }
  Flash sink{c,target,header+12,msNow(),0};
  bool ok=stopCapture() && c.write(uint8_t('R'))==1 &&
          install(sink,get32(header+8),buffer,sizeof buffer);
  c.write(uint8_t(ok?'B':'E'));
  c.stop();
  // Clear every touch, queued command and link generation, including on upload failure.
  delay(200);
  ESP.restart();
}
void server(void*) {
  WiFiServer listener(3232);
  listener.begin();
  for (;;) {
    WiFiClient c=listener.available();
    if (c) { c.setNoDelay(true); serve(c); c.stop(); }
    delay(50);
  }
}
}
