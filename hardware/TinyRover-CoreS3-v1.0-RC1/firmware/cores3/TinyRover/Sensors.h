#pragma once
#include "Common.h"
#include "RangeRetry.h"
VL53L1X front;
VL53L0X rear;
uint8_t hub = 0x70;
bool port(uint8_t n) {
  Wire.beginTransmission(hub);
  Wire.write(uint8_t(1u << n));
  return Wire.endTransmission() == 0;
}
// The library's stop clears a factory value that its init reads back. Without this the sensor
// measures only noise until its power is cut: a restart of the CoreS3 alone does not help.
bool resetRear() {
  rear.writeReg(VL53L0X::SOFT_RESET_GO2_SOFT_RESET_N, 0);
  bool held = false;                     // its identity reads 0 while it is held in reset
  for (int i = 0; i < 10 && !held; i++) {
    delay(2);
    held = rear.readReg(0xc0) == 0 && !rear.last_status;
  }
  rear.writeReg(VL53L0X::SOFT_RESET_GO2_SOFT_RESET_N, 1);
  for (int i = 0; i < 20; i++) {
    delay(2);
    if (rear.readReg(0xc0) == 0xee && !rear.last_status) return held;
  }
  return false;
}
bool ack(uint8_t address) {
  Wire.beginTransmission(address);
  return !Wire.endTransmission();
}
bool raw(uint8_t addr, uint8_t* bytes, int count) {
  if (Wire.requestFrom(addr, (uint8_t)count) != count) return false;
  for (int i = 0; i < count; i++) bytes[i] = Wire.read();
  return true;
}
bool sendCmd(uint8_t addr, uint8_t a, int b = -1) {
  Wire.beginTransmission(addr);
  Wire.write(a);
  if (b >= 0) Wire.write(uint8_t(b));
  return !Wire.endTransmission();
}
uint8_t crc8(const uint8_t* p) {
  uint8_t c = 255;
  for (int i = 0; i < 2; i++) {
    c ^= p[i];
    for (int j = 0; j < 8; j++) c = (c << 1) ^ ((c & 128) ? 0x31 : 0);
  }
  return c;
}
void ranges(void*) {
  while (!Wire.begin(2, 1, 100000)) delay(2000);
  Wire.setTimeOut(18);
  for (;;) {
    hub = ack(0x71) ? 0x71 : 0x70;
    if (!ack(hub)) {
      delay(1500);
      continue;
    }
    {
      Guard l;
      dataNow.hub = hub;
    }
    RangeRetry f, r;
    bool u = false, env = false, waitEnv = false;
    uint32_t tu = msNow(), te = 0, probe = tu - 2000, check = tu;
    unsigned misses = 0;
    for (;;) {
      if (resting.load()) {             // old ranges expire by themselves: nothing drives on them
        if (f.running && port(0)) front.stopContinuous();
        if (r.running && port(1)) rear.writeReg(VL53L0X::SYSRANGE_START, 1);   // stops, clears nothing
        while (resting.load()) delay(50);
        break;                          // start both sensors afresh
      }
      const uint32_t now = msNow();
      if (now - check >= 250) {
        check = now;
        misses = ack(hub) ? 0 : misses + 1;
        if (misses >= 3) break;
      }
      if (f.due(now)) {
        { Guard l; dataNow.front = Distance(); dataNow.frontStatus = -1; }
        front.setTimeout(100);
        const bool ok = port(0) && ack(0x29) && front.init() &&
            front.setDistanceMode(VL53L1X::Long) && front.setMeasurementTimingBudget(50000);
        if (ok) front.startContinuous(65);
        f.start(ok, msNow());
      }
      if (r.due(now)) {
        { Guard l; dataNow.rear = Distance(); dataNow.rearStatus = -1; }
        rear.setTimeout(100);
        const bool ok = port(1) && ack(0x29) && resetRear() && rear.init();
        if (ok) {
          rear.setTimeout(25);
          rear.startContinuous(65);
        }
        r.start(ok, msNow());
      }
      if (now - probe >= 2000) {
        probe = now;
#if TINYROVER_GUIDE_TOF1 == 1
        if (!u) {
          int address = -1, trigger = -1;
          if (port(2)) {
            Wire.beginTransmission(0x57);
            address = Wire.endTransmission();
            if (!address) {
              Guard l;
              dataNow.probeSonar(0, msNow());
            }
            Wire.beginTransmission(0x57);
            Wire.write(uint8_t(1));
            trigger = Wire.endTransmission();
            u = trigger == 0;
            tu = msNow();
          }
          Guard l;
          // Either ACK latches the sonar. Only two explicit NACKs permit absence.
          dataNow.probeSonar(!address || !trigger ? 0 :
                             address == 2 && trigger == 2 ? 2 : -1, msNow());
        }
#else
        if (!u && port(2) && sendCmd(0x57, 1)) { u = true; tu = msNow(); }
#endif
        if (!env) env = hub != 0x70 && port(3) && ack(0x44);
      }
      if (f.running && port(0) && front.dataReady() && front.last_status == 0) {
        int mm = front.read(false);
        if (front.last_status != 0 || front.ranging_data.range_status != VL53L1X::RangeValid ||
            mm < 40 || mm > 4000)
          mm = -1;
        if (!front.last_status) f.last = msNow();
        const int status = front.last_status ? -1 : int(front.ranging_data.range_status);
        Guard l;
        dataNow.front = {mm, msNow()};
        dataNow.frontStatus = status;
      }
      if (r.running && port(1) && (rear.readReg(0x13) & 7) && !rear.last_status) {
        int status = (rear.readReg(0x14) >> 3) & 15;
        int mm = rear.readRangeContinuousMillimeters();
        if (status != 11 || rear.timeoutOccurred() || rear.last_status || mm < 30 || mm > 2000)
          mm = -1;
        if (!rear.last_status) r.last = msNow();
        if (rear.timeoutOccurred() || rear.last_status) status = -1;
        Guard l;
        dataNow.rear = {mm, msNow()};
        dataNow.rearStatus = status;
      }
#if TINYROVER_GUIDE_TOF1 == 1
      const bool readSonar = u && msNow() - tu >= 130;
      if (readSonar && !port(2)) {
        Guard l;
        dataNow.sonarFault = true;  // retain the last close reading for ordinary modes
        u = false;
      } else if (readSonar) {
#else
      if (u && msNow() - tu >= 130 && port(2)) {
#endif
        uint8_t b[3];
        int mm = -1;
        if (raw(0x57, b, 3)) mm = ((int(b[0]) << 16) | (b[1] << 8) | b[2]) / 1000;
        if (mm < 20 || mm > 4500) mm = -1;
        {
          Guard l;
          dataNow.sonar = {mm, tu};
#if TINYROVER_GUIDE_TOF1 == 1
          dataNow.sonarFault = mm < 0;
#endif
        }
        u = sendCmd(0x57, 1);
        tu = msNow();
#if TINYROVER_GUIDE_TOF1 == 1
        if (!u) {
          Guard l;
          dataNow.sonarFault = true;
        }
#endif
      }
      if (env && msNow() - te >= (waitEnv ? 20 : 2000) && port(3)) {
        if (!waitEnv)
          waitEnv = sendCmd(0x44, 0x24, 0);
        else {
          uint8_t b[6];
          if (raw(0x44, b, 6) && crc8(b) == b[2] && crc8(b + 3) == b[5]) {
            Guard l;
            dataNow.temp100 = -4500 + 17500 * ((b[0] << 8) | b[1]) / 65535;
            dataNow.rh100 = 10000 * ((b[3] << 8) | b[4]) / 65535;
            dataNow.envAt = msNow();
          }
          waitEnv = false;
        }
        te = msNow();
      }
      delay(12);
    }
    {
      Guard l;
      dataNow.hub = 0;
#if TINYROVER_GUIDE_TOF1 == 1
      dataNow.sonarAbsent = false;
#endif
      dataNow.front = dataNow.rear = dataNow.sonar = Distance();
      dataNow.frontStatus = dataNow.rearStatus = -1;
      dataNow.envAt = 0;
    }
    delay(500);
  }
}
bool light = false;
void startLight() {
  auto& i = M5.In_I2C;
  light = i.writeRegister8(0x23, 0x80, 1, 100000) && i.writeRegister8(0x23, 0x83, 4, 100000) &&
          i.writeRegister8(0x23, 0x81, 3, 100000);
}
struct ImuPoint {
  uint32_t at;
  float ax, ay, az, gx, gy, gz;
};
ImuPoint hist[32];
uint32_t samples = 0;
#include "PanelPower.h"
PanelPower panelPower;  // Protected by Guard, alongside dataNow.
void sampleBattery(uint32_t now) {
  static uint32_t last = 0;
  static bool sampled = false;
  if (sampled && now - last < 2000) return;
  sampled = true;
  last = now;
  int v = M5.Power.getBatteryVoltage(), pct = M5.Power.getBatteryLevel();
  uint8_t status[2] = {};
  bool ok = M5.In_I2C.readRegister(0x34, 0x00, status, 2, 100000);
  Guard l;
  panelPower.sample(ok, status[0], status[1]);
  dataNow.bat = pct;
  dataNow.mV = v;
}

void sampleImu() {
  static uint32_t last = 0, shocks = 0, tilts = 0, upright = 0, leans = 0;
  static float mx = 0, my = 0, mz = 0, px = 0, py = 0, pz = 0, jitter = 0;
  static float x = 0, y = 0, z = 0;
  static int count = 0;
  uint32_t now = msNow();
  if (now - last >= 10) {
    last = now;
    ImuPoint p = {now};
    bool ok = M5.Imu.getAccel(&p.ax, &p.ay, &p.az) && M5.Imu.getGyro(&p.gx, &p.gy, &p.gz);
    float a = sqrtf(p.ax * p.ax + p.ay * p.ay + p.az * p.az);
    if (ok && std::isfinite(a) && std::isfinite(p.gx + p.gy + p.gz)) {
      if (count < 50) {
        if (a > .92f && a < 1.08f && fabs(p.gx) + fabs(p.gy) + fabs(p.gz) < 10) {
          x += p.ax / 50;
          y += p.ay / 50;
          z += p.az / 50;
          ++count;
        } else {
          count = 0;
          x = y = z = 0;
        }
      }
      float dot = x * p.ax + y * p.ay + z * p.az;
      if (a > 2.2f || a < .28f) shocks = now;
      // Slow mean of 0.15 s: how it stands. In 9 drives it never leaned more than 25 degrees.
      const float k = .1f;
      mx += (p.ax - mx) * k; my += (p.ay - my) * k; mz += (p.az - mz) * k;
      const float m = sqrtf(mx * mx + my * my + mz * mz), rest = sqrtf(x * x + y * y + z * z);
      if (count == 50 && x * mx + y * my + z * mz < .866f * m * rest) leans = now;      // 30 degrees
      // Jitter between two readings, over 0.3 s: rolling wheels shake it, a held car stands still.
      const float jx = p.ax - px, jy = p.ay - py, jz = p.az - pz;
      px = p.ax; py = p.ay; pz = p.az;
      jitter += (jx * jx + jy * jy + jz * jz - jitter) * .05f;
      if (count == 50 && dot < .5f * a) tilts = now;
      else upright = now;
      Guard l;
      auto& s = dataNow;
      hist[samples++ % 32] = p;
      s.ax = p.ax;
      s.ay = p.ay;
      s.az = p.az;
      s.gx = p.gx;
      s.gy = p.gy;
      s.gz = p.gz;
      s.imuAt = now;
      s.ok = count == 50;
      s.hitAt = shocks;
      s.tiltAt = tilts;
      s.hit = shocks && now - shocks < 1000;
      s.tilt = tilts && now - tilts < 1000;
      s.lean = leans && now - leans < 1000;
      s.shake = count == 50 ? sqrtf(jitter) : -1;
      s.fallen = tilts == now && now - upright >= 300;
    }
  }
}

void sampleLight() {
  static uint32_t aux = 0;
  const uint32_t now = msNow();
  if (light && now - aux >= 150) {
    aux = now;
    uint8_t b[7];
    if (M5.In_I2C.readRegister(0x23, 0x88, b, 7, 100000)) {
      Guard l;
      dataNow.ch1 = b[0] + 256 * b[1];
      dataNow.ch0 = b[2] + 256 * b[3];
      dataNow.prox = b[5] + 256 * (b[6] & 7);
      dataNow.lightAt = now;
    }
  }
}
