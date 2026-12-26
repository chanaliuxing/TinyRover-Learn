#pragma once
#include <stdint.h>
#include <stdio.h>

// Keep x=240..319 free for CAL/BACK, including the longest offline status.
template<class Display>
void drawStatusLine(Display& lcd, int pct, int mv, const char* status, uint16_t color) {
  const bool valid = mv > 0 && pct >= 0 && pct <= 100;
  const uint16_t ink = !valid ? 0xbdf7 : pct <= 10 ? 0xfa49 : pct <= 20 ? 0xff86 : 0x67f0;
  lcd.drawRect(3, 5, 22, 13, ink);
  lcd.fillRect(25, 9, 2, 5, ink);
  if (valid && pct) lcd.fillRect(5, 7, (18 * pct + 99) / 100, 9, ink);
  char label[6] = "--%";
  if (valid) snprintf(label, sizeof label, "%d%%", pct);
  lcd.setTextSize(2);
  lcd.setTextColor(ink);
  lcd.setCursor(30, 4);
  lcd.print(label);
  if (lcd.textWidth(status) > 154) lcd.setTextSize(1, 2);
  lcd.setTextColor(color);
  lcd.setCursor(160 - lcd.textWidth(status) / 2, 4);
  lcd.print(status);
  lcd.setTextSize(2);
}
