#pragma once
#include <Preferences.h>
#include <ESPmDNS.h>
#include "HostSwitch.h"
static const char setupPage[] PROGMEM =
    R"SETUP(<!doctype html><html lang=zh><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>TinyRover · 家庭网络</title>
<style>*{box-sizing:border-box}body{margin:10vh auto;padding:22px;max-width:440px;background:#091622;color:#edf6ff;font:16px system-ui}
small{color:#73deca;letter-spacing:2px}input,button{display:block;width:100%;border:0;padding:14px;margin:8px 0 20px;font:inherit;border-radius:10px}
input{background:#20374a;color:white}button{cursor:pointer;background:#71e0c9;color:#05312f;font-weight:bold}
p{color:#bdd0dc;line-height:1.65}output{color:#ffcc77}</style>
<small>TINYROVER / SETUP</small><h1>连接家里的 Wi-Fi</h1>
<p>请输入 2.4 GHz 网络的名称和密码。设置只提交给当前连接的 CoreS3，保存后设备会重启。</p>
<form id=setup autocomplete=off><label>网络名称 SSID<input name=ssid required maxlength=32 autocapitalize=off spellcheck=false></label>
<label>家庭 Wi-Fi 密码<input type=password name=pass required minlength=8 maxlength=63></label>
<label>电脑的局域网 IPv4（请在电脑上先启动主机程序）<input name=ip required maxlength=15 placeholder="192.168.1.23"></label>
<label>电脑生成的 32 位配对密钥<input type=password name=key required minlength=32 maxlength=32 pattern="[a-f0-9]{32}"></label>
<button>保存并重启</button></form><output id=info></output>
<script>
document.querySelector('form').onsubmit=async e=>{
 e.preventDefault();const btn=document.querySelector('button'),info=document.querySelector('output');
 const body=new URLSearchParams(new FormData(e.target));
 const size=n=>new TextEncoder().encode(body.get(n)).length;
 if(size('ssid')>32||size('pass')>63){info.textContent='网络名最多 32 字节，密码最多 63 字节。';return}
 btn.disabled=true;info.textContent='正在保存…';
 try{let r=await fetch('/configure',{method:'POST',headers:{'X-Setup':'1'},body});
 if(!r.ok)throw Error('save');e.target.reset();info.textContent='已保存。切回家庭 Wi-Fi，电脑打开 http://127.0.0.1:8787/ 。'}
 catch{info.textContent='检查 IPv4、配对密钥和屏幕。如未重启，请确认仍连着 Rover 热点再试。';btn.disabled=false}
};
</script></html>)SETUP";
static WebServer web(80);
static std::atomic<uint32_t> rebootAt{0};
static std::atomic<bool> savingConfig{false};

// The low two bits hold the state; the remaining bits identify a particular prompt.
// A touch from a dismissed prompt cannot approve its replacement, even if the PIN repeats.
enum PairAnswer : uint32_t { pairPending = 1, pairAccepted, pairRejected };
static std::atomic<uint32_t> pairPrompt{0};
constexpr uint32_t pairAnswerMask = 3;
constexpr uint32_t pairTimeoutMs = 25000;

class SetupServerCallbacks : public NimBLEServerCallbacks {
  uint32_t generation = 0, connection = 0;
  uint16_t peer = BLE_HS_CONN_HANDLE_NONE;
  bool confirmed = false;
  bool authenticated = false;

  void onConnect(NimBLEServer* server, ble_gap_conn_desc* conn) override {
    if (peer != BLE_HS_CONN_HANDLE_NONE) {
      server->disconnect(conn->conn_handle);
      return;
    }
    peer = conn->conn_handle;
    ++connection;
    confirmed = authenticated = false;
  }

  void onDisconnect(NimBLEServer*, ble_gap_conn_desc* conn) override {
    if (peer != conn->conn_handle) return;
    peer = BLE_HS_CONN_HANDLE_NONE;
    confirmed = authenticated = false;
  }

  // Reject a peer that tries passkey entry instead of numeric comparison.
  uint32_t onPassKeyRequest() override { return UINT32_MAX; }

  bool onConfirmPIN(uint32_t pin) override {
    if (peer == BLE_HS_CONN_HANDLE_NONE || pin > 999999 || rebootAt.load()) return false;
    const uint32_t prompt = (++generation << 22) | (pin << 2) | pairPending;
    const uint32_t started = msNow();
    confirmed = false;
    pairPrompt.store(prompt);
    while (msNow() - started < pairTimeoutMs) {
      const uint32_t answer = pairPrompt.load() & pairAnswerMask;
      if (answer != pairPending) {
        confirmed = answer == pairAccepted;
        break;
      }
      vTaskDelay(pdMS_TO_TICKS(10) + 1);
    }
    pairPrompt.store(0);
    return confirmed;
  }

  void onAuthenticationComplete(ble_gap_conn_desc* conn) override {
    authenticated = peer == conn->conn_handle && confirmed &&
                    conn->sec_state.encrypted && conn->sec_state.authenticated;
    if (!authenticated) NimBLEDevice::getServer()->disconnect(conn->conn_handle);
  }

 public:
  uint32_t session() const { return connection; }

  bool allows(const ble_gap_conn_desc* conn) const {
    return authenticated && peer == conn->conn_handle &&
           conn->sec_state.encrypted && conn->sec_state.authenticated;
  }
};
static SetupServerCallbacks setupSecurity;
bool loadConfig(Config& config) {
  Preferences pref;
  if (!pref.begin("tr1", true)) return false;
  const bool found = pref.getBytes("cfg", &config, sizeof config) == sizeof config;
  pref.end();
  return found;
}

bool validWifi(size_t ssidLength, size_t passLength) {
  return ssidLength >= 1 && ssidLength <= 32 && passLength >= 8 && passLength <= 63;
}

bool saveConfig(const String& net, const String& pw, const String& ip, const String& key,
                bool allowSavedWifi = false) {
  const bool reuseWifi = allowSavedWifi && !net.length() && !pw.length();
  IPAddress addr;
  if ((!reuseWifi && (!validWifi(net.length(), pw.length()) ||
                     strlen(net.c_str()) != net.length() || strlen(pw.c_str()) != pw.length())) ||
      key.length() != 32 || !addr.fromString(ip) || addr.toString() != ip ||
      !(addr[0] == 10 || (addr[0] == 192 && addr[1] == 168) ||
        (addr[0] == 172 && addr[1] >= 16 && addr[1] <= 31)))
    return false;
  for (int i = 0; i < 32; i++) {
    const char ch = key[i];
    if (!((ch >= '0' && ch <= '9') || (ch >= 'a' && ch <= 'f'))) return false;
  }

  if (savingConfig.exchange(true)) return false;
  Config c = {};
  if (reuseWifi) {
    // Read only until a complete configuration with usable Wi-Fi has been found.
    if (!loadConfig(c) ||
        !validWifi(strnlen(c.ssid, sizeof c.ssid), strnlen(c.pass, sizeof c.pass))) {
      savingConfig.store(false);
      return false;
    }
  } else {
    net.toCharArray(c.ssid, sizeof c.ssid);
    pw.toCharArray(c.pass, sizeof c.pass);
  }
  memset(c.ip, 0, sizeof c.ip);
  ip.toCharArray(c.ip, sizeof c.ip);
  key.toCharArray(c.key, sizeof c.key);

  Preferences pref;
  bool saved = false;
  // The remembered computers go first: without them the rover uses the address of its pairing, old or new.
  if (hostSwitch::forget() && pref.begin("tr1", false)) {
    // Replace the configuration as a single NVS blob. Never erase the prior value first.
    saved = pref.putBytes("cfg", &c, sizeof c) == sizeof c;
    pref.end();
#ifdef TINYROVER_HOST_OVERRIDE
    // This build starts from its built-in address: the newly paired computer has to be written down.
    hostSwitch::Record fresh;
    fresh.magic = hostSwitch::magic;
    fresh.active = hostSwitch::parse(ip.c_str());
    saved = saved && hostSwitch::save(fresh);
#endif
  }
  if (saved) rebootAt.store(msNow());
  else savingConfig.store(false);
  return saved;
}
class SetupCallbacks : public NimBLECharacteristicCallbacks {
  std::string bytes;
  bool receiving = false;
  uint32_t transfer = 0;
  void onRead(NimBLECharacteristic* ch, ble_gap_conn_desc* conn) override {
    if (!setupSecurity.allows(conn) || transfer != setupSecurity.session())
      ch->setValue(std::string("invalid"));
  }
  void onWrite(NimBLECharacteristic* ch, ble_gap_conn_desc* conn) override {
    const std::string chunk = ch->getValue();
    if (!setupSecurity.allows(conn)) {
      receiving = false;
      bytes.clear();
      ch->setValue(std::string("invalid"));
      return;
    }
    if (rebootAt.load()) {
      ch->setValue(std::string("saved"));
      return;
    }
    if (chunk == "!") {
      receiving = true;
      transfer = setupSecurity.session();
      bytes.clear();
      ch->setValue(std::string("ready"));
      return;
    }
    ch->setValue(std::string("invalid"));
    if (!receiving || transfer != setupSecurity.session() || chunk.empty() || chunk.size() > 19 ||
        bytes.size() + chunk.size() > 146 || chunk.find('\0') != std::string::npos) {
      receiving = false;
      bytes.clear();
      return;
    }
    bytes += chunk;
    const size_t a = bytes.find('\n');
    const size_t b = a == std::string::npos ? a : bytes.find('\n', a + 1);
    const size_t c = b == std::string::npos ? b : bytes.find('\n', b + 1);
    const size_t end = c == std::string::npos ? c : bytes.find('\n', c + 1);
    if (end == std::string::npos) {
      ch->setValue(std::string("receiving"));
      return;
    }
    const bool ok = end == bytes.size() - 1 &&
                    saveConfig(bytes.substr(0, a).c_str(), bytes.substr(a + 1, b - a - 1).c_str(),
                               bytes.substr(b + 1, c - b - 1).c_str(),
                               bytes.substr(c + 1, end - c - 1).c_str(), true);
    ch->setValue(std::string(ok ? "saved" : "invalid"));
    receiving = false;
    bytes.clear();
  }
};
void setupNetwork() {
  // Setup is entered before the WebSocket or touch driving loop starts.
  {
    Guard lock;
    gate.stop(msNow(), "setup");
    outputs();
  }
  setupMode = true;
  WiFi.disconnect();
  WiFi.mode(WIFI_AP);
  WiFi.softAP(device, pass, 6, 0, 1);
  const char* headers[] = {"X-Setup"};
  web.collectHeaders(headers, 1);
  web.on("/", HTTP_GET, [] {
    web.sendHeader("X-Frame-Options", "DENY");
    web.send_P(200, "text/html; charset=utf-8", setupPage);
  });
  web.on("/configure", HTTP_POST, [] {
    bool ok = web.header("X-Setup") == "1" &&
              saveConfig(web.arg("ssid"), web.arg("pass"), web.arg("ip"), web.arg("key"));
    web.send(ok ? 200 : 400, "text/plain", ok ? "OK" : "invalid");
  });
  web.begin();
  NimBLEDevice::init(device);
  NimBLEDevice::setSecurityAuth(false, true, true);
  NimBLEDevice::setSecurityIOCap(BLE_HS_IO_DISPLAY_YESNO);
  auto s = NimBLEDevice::createServer();
  s->setCallbacks(&setupSecurity, false);
  auto sv = s->createService("72dc0001-27f3-42ad-b2ec-c4fb01388ca1");
  sv->createCharacteristic("72dc0004-27f3-42ad-b2ec-c4fb01388ca1",
                           NIMBLE_PROPERTY::READ | NIMBLE_PROPERTY::READ_AUTHEN |
                               NIMBLE_PROPERTY::WRITE | NIMBLE_PROPERTY::WRITE_AUTHEN,
                           32)
      ->setCallbacks(new SetupCallbacks);
  sv->start();
  auto adv = NimBLEDevice::getAdvertising();
  adv->addServiceUUID(sv->getUUID());
  adv->setName(device);
  adv->setScanResponse(true);
  adv->start();
}
bool startHomeConnection(bool force) {
  WiFi.persistent(false);
  WiFi.mode(WIFI_STA);
  snprintf(device, sizeof device, "Rover-%04X", unsigned(ESP.getEfuseMac() & 65535));
  snprintf(pass, sizeof pass, "%08lX%04lX", (unsigned long)esp_random(),
           (unsigned long)(esp_random() & 65535));
  if (force || !loadConfig(home)) {
    if (otaLocked.load()) return false;
    setupNetwork();
    return false;
  }
  WiFi.setAutoReconnect(true);
  WiFi.begin(home.ssid, home.pass);
  return true;
}
