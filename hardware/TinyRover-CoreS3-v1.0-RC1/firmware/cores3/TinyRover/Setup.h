#pragma once
#include <Preferences.h>
#include <ESPmDNS.h>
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
static volatile uint32_t rebootAt = 0;
bool saveConfig(String net, String pw, String ip, String key) {
  IPAddress addr;
  if (!net.length() || net.length() > 32 || pw.length() < 8 || pw.length() > 63 ||
      key.length() != 32 || !addr.fromString(ip) || addr.toString() != ip ||
      !(addr[0] == 10 || (addr[0] == 192 && addr[1] == 168) ||
        (addr[0] == 172 && addr[1] >= 16 && addr[1] <= 31)) ||
      strlen(net.c_str()) != net.length() || strlen(pw.c_str()) != pw.length())
    return false;
  for (int i = 0; i < 32; i++)
    if (!isxdigit(key[i]) || isupper(key[i])) return false;
  Config c = {};
  net.toCharArray(c.ssid, 33);
  pw.toCharArray(c.pass, 64);
  ip.toCharArray(c.ip, 16);
  key.toCharArray(c.key, 33);
  Preferences pref;
  if (!pref.begin("tr1", false)) return false;
  bool saved = pref.putBytes("cfg", &c, sizeof c) == sizeof c;
  pref.end();
  if (saved) rebootAt = msNow();
  return saved;
}
class SetupCallbacks : public NimBLECharacteristicCallbacks {
  std::string bytes;
  void onWrite(NimBLECharacteristic* ch) override {
    std::string chunk = ch->getValue();
    if (chunk == "!") {
      bytes.clear();
      ch->setValue(std::string("ready"));
      return;
    }
    bytes += chunk;
    ch->setValue(std::string("receiving"));
    if (bytes.size() > 160) {
      bytes.clear();
      ch->setValue(std::string("invalid"));
      return;
    }
    if (!bytes.size() || bytes.back() != '\n') return;
    int a = bytes.find('\n'), b = bytes.find('\n', a + 1), c = bytes.find('\n', b + 1);
    if (a<0 || b<0 || c<0 || c==int(bytes.size())-1) return;
    bool ok = a > 0 && b > a && c > b && c < int(bytes.size()) - 1 &&
              bytes.find('\0') == std::string::npos &&
              saveConfig(bytes.substr(0, a).c_str(), bytes.substr(a + 1, b - a - 1).c_str(),
                         bytes.substr(b + 1, c - b - 1).c_str(),
                         bytes.substr(c + 1, bytes.size() - 2 - c).c_str());
    ch->setValue(std::string(ok ? "saved" : "invalid"));
    bytes.clear();
  }
};
void setupNetwork() {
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
  NimBLEDevice::setSecurityIOCap(BLE_HS_IO_DISPLAY_ONLY);
  NimBLEDevice::setSecurityPasskey(atoi(blePin));
  auto s = NimBLEDevice::createServer();
  auto sv = s->createService("72dc0001-27f3-42ad-b2ec-c4fb01388ca1");
  sv->createCharacteristic("72dc0004-27f3-42ad-b2ec-c4fb01388ca1",
                           NIMBLE_PROPERTY::READ | NIMBLE_PROPERTY::READ_AUTHEN |
                               NIMBLE_PROPERTY::WRITE | NIMBLE_PROPERTY::WRITE_AUTHEN,
                           32)
      ->setCallbacks(new SetupCallbacks);
  sv->start();
  auto adv = NimBLEDevice::getAdvertising();
  adv->addServiceUUID(sv->getUUID());
  adv->setScanResponse(true);
  adv->start();
}
bool connectHome(bool force) {
  WiFi.persistent(false);
  WiFi.mode(WIFI_STA);
  snprintf(device, sizeof device, "Rover-%04X", unsigned(ESP.getEfuseMac() & 65535));
  snprintf(pass, sizeof pass, "%08lX%04lX", (unsigned long)esp_random(),
           (unsigned long)(esp_random() & 65535));
  snprintf(blePin, sizeof blePin, "%06lu", (unsigned long)(100000 + esp_random() % 900000));
  Preferences p;
  bool ok = false;
  if (!force && p.begin("tr1", true)) {
    ok = p.getBytes("cfg", &home, sizeof home) == sizeof home;
    p.end();
  }
  if (ok) {
    WiFi.setAutoReconnect(true);
    WiFi.begin(home.ssid, home.pass);
    for (int i = 0; i < 180 && !WiFi.isConnected(); i++) delay(100);
    if (WiFi.isConnected()) {
      WiFi.setSleep(false);
      return true;
    }
  }
  setupNetwork();
  return false;
}
