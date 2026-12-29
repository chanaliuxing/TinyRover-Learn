// Synthetic paired probe only. tests/roam_duty.sh extracts the existing World.
// Clip the tail of the first straight push once. No production code or tuning.
#include "world.h"

static void clip(World& w) {
  auto& r = w.g.roam;
  if (w.starts != 1 || !w.before || w.g.moving != 1 || r.phase != Roam::Forward ||
      r.tight || r.rushing || r.meterMm >= 0 || r.poweredMs < 200 || r.v < .45f) return;
  r.powered = false;
  r.switchedAt = w.g.ended = w.t;
  w.g.moving = 0;
}

struct Input {
  S test;
  int gain = 700;
  float drag = 1.7f;
  int dead = 400, wall = 0;
  float shake = -1;
  bool eyes = false;
};

static void setup(World& w, const Input& p) {
  w.car.gain = p.gain;
  w.car.drag = p.drag;
  w.car.dead = p.dead / 1000.f;
  w.feels = true;
  w.eyes = p.eyes;
  if (p.wall && p.test != "appear") w.car.walls.push_back({float(p.wall), -5000, float(p.wall), 5000});
  if (p.test == "lateWall") { w.reach = 600; w.knocking = true; }
  if (p.test == "stuck" || p.test == "jam" || p.test == "farJam" || p.test == "drift6" ||
      p.test == "drift10" || p.test == "rearLeaves" || p.test == "floorEcho" || p.test == "floorTilt")
    w.car.stuckNow = true;
  if (p.test == "drift6") w.car.shift = 6;
  if (p.test == "drift10") w.car.shift = 10;
  if (p.test == "farFixed" || p.test == "appear" || p.test == "farJam" || p.test == "drift6" || p.test == "drift10" ||
      p.test == "rearLeaves" || p.test == "rearWall" || p.test == "floorEcho" || p.test == "floorTilt")
    w.fixedFront = 2400;
  if (p.test == "stuck") w.fixedFront = 2000;
  if (p.test == "back") {
    w.car.walls.push_back({-700, -5000, -700, 5000});
    w.fixedFront = 700;
  }
  assert(w.begin() == "accepted");
}

// Exactly equal sensor inputs and requests on the first straight. No wall,
// no camera. Fixed vibration is an observability test, not an IMU model.
static void ambiguity() {
  World a, b, c;
  setup(a, {"rest",700,1.7f,600});
  setup(b, {"slide",1500,.6f,200});
  setup(c, {"jam"});
  for (int i = 0; i < 2601; i += 3) {
    for (auto* w : {&a,&b,&c}) { w->d.shake = .11f; w->one(); }
    for (auto* w : {&b,&c}) {
      assert(w->d.front.mm == a.d.front.mm && w->d.front.at == a.d.front.at &&
             w->d.rear.mm == a.d.rear.mm && w->d.rear.at == a.d.rear.at &&
             w->d.frontStatus == a.d.frontStatus && w->d.rearStatus == a.d.rearStatus &&
             w->d.gy == a.d.gy && w->g.moving == a.g.moving && w->g.roam.v == a.g.roam.v);
    }
  }
  assert(a.car.v == 0 && a.car.driven > 0 && b.car.v > 150 && c.car.driven == 0);
}

// A real wall behind a moving car and an object leaving a jammed car
// can give exactly the same rear distance, even with two open pictures.
// A smooth sloping floor echo is synthesized in World's 220..330 mm range.
static void rearSample(World& w, const S& test, int ms, float travel) {
  w.freezeRear = true;
  if (w.t % 72) return;
  const bool floor = test == "floorEcho" || test == "floorTilt";
  const int mm = floor ? 220 + std::max(0, std::min(110, (ms - 600) / 8))
                       : 500 + int(travel);
  w.d.rear = Distance(mm,w.t);
  w.d.rearStatus = 11;
}

static void rearAmbiguity() {
  World car, object;
  setup(car, {"rearWall",700,1.7f,400,0,.20f,true});
  setup(object, {"rearLeaves",700,1.7f,400,0,.20f,true});
  bool fooled = false;
  for (int i = 0; i <= 2100; i += 3) {
    auto travel = car.car.x;
    for (auto* w : {&car,&object}) {
      rearSample(*w,"rearWall",i,travel);
      w->d.shake = .20f;
      w->one();
    }
    assert(car.g.moving == object.g.moving && car.d.gy == object.d.gy &&
           car.d.front.mm == object.d.front.mm && car.d.rear.mm == object.d.rear.mm);
    for (int j = 0; j < 3; ++j) assert(car.g.roam.eye[j] == object.g.roam.eye[j]);
    auto& r = object.g.roam;
    if (r.thing() && r.echo[7]-r.echo[0] >= 80 && r.eye[1] >= 1500 && r.eyeThen[1] >= 1500)
      fooled = true;
  }
  assert(fooled && car.car.x > 100 && object.car.x == 0);
}

// Independent 200 ms far-distance window. This observer NEVER adjusts
// speed, acceleration, clearance, progress timers or motor commands.
struct Meter {
  int anchor = -1, last = -1, windows = 0, closing = 0, below = 0;
  uint32_t since = 0, seen = 0;
  float measured = 0, truth = 0, gate = 0;
  void sample(const World& w, float before) {
    const auto& d = w.d;
    if (d.front.at == seen) return;
    int mm = d.front.mm;
    if (mm < 1500 || mm > 4000 || d.frontStatus != 0 || w.g.roam.turning()) {
      anchor = -1;
    } else if (anchor < 0 || abs(mm-last) > 250 || d.front.at-seen >= 220) {
      anchor = mm; since = d.front.at;
    } else if (d.front.at-since >= 200) {
      ++windows;
      if (anchor-mm >= 30) {
        ++closing;
        const float speed = 1000.f*(anchor-mm)/(d.front.at-since);
        measured += speed; truth += before; gate += 1000*w.g.roam.v;
        below += speed < before;
      }
      anchor = mm; since = d.front.at;
    }
    seen = d.front.at;
    last = mm;
  }
  float mean(float sum) const { return closing ? sum/closing : -1; }
};

static std::vector<int> run(int pair, const Input& p, int trial, const std::vector<int>& original) {
  World w;
  setup(w, p);
  const uint32_t base = w.t;
  if (p.test == "link") { w.silentFrom = base + 2100; w.silentTo = base + 30000; }
  int first = -1, off = -1, again = -1, end = -1, back = -1, secondEnd = -1;
  int window = 0, still = 0, streak = 0, longest = 0, low = 0, on = 0, reverse = 0;
  int staleOn = 0, extra = 0, trigger = -1, cut = -1;
  float est = -1, actual = -1, after = -1, peak = 0, speed2601 = -9999, x2601 = -9999;
  int maxRear = -1, firstTurnBack = -1, cause = -1, lastRef = -1, maxMeterAge = -1;
  int empty = 0, repush = 0, resume = -1, heldAt = -1, reverseDecision = -1;
  float releaseV = -1, decisionX = 0, travelBeforeStop = -1, firstImpact = -1;
  bool rollingAfterDecision = false;
  Meter meter;
  float startV = 0;
  World reference;
  if (p.test == "rearLeaves") setup(reference,{"rearWall",700,1.7f,400,0,.20f,true});
  std::vector<int> trace;
  const int horizon = p.test == "stuck" ? 120000 : 12000;
  for (int i = 0; i < horizon && (w.g.mode == ROAM || heldAt >= 0); i += 3) {
    if (p.shake >= 0) w.d.shake = p.shake;
    if (p.test == "closing") w.fixedFront = std::max(400,int(2900-w.car.x));
    if (p.test == "rearLeaves") {
      rearSample(w,p.test,i,reference.car.x);
      rearSample(reference,"rearWall",i,reference.car.x);
      reference.d.shake = .20f;
      reference.one();
    }
    if (p.test == "rearWall" || p.test == "floorEcho" || p.test == "floorTilt")
      rearSample(w,p.test,i,w.car.x);
    if (p.test == "floorTilt" && i >= 1302) w.d.lean = true;
    if (i >= 900) {
      if (p.test == "frontLost") w.freezeFront = true;
      if (p.test == "rearLost") w.freezeRear = true;
      if (p.test == "rearError") w.rearError = true;
      if (p.test == "near") w.fixedFront = 60;
    }
    if (p.test == "shortGap") w.freezeFront = i % 3000 >= 750 && i % 3000 < 1200;
    if (i == 900) {
      if (p.test == "stop") w.g.stop(w.t, "stop");
      if (p.test == "touch") { LocalPad pad; pad.sample(w.g,w.d,w.t,1,0,true); }
      if (p.test == "fallen") w.d.fallen = true;
      if (p.test == "tilt") w.d.tilt = true;
      if (p.test == "imu") { w.d.imuAt = w.t - 120; w.g.tick(w.t, w.d); }
    }
    auto& r = w.g.roam;
    const auto prior = r.phase;
    const auto refAt = r.refAt;
    const float before = w.car.v;
    w.one(trial == 1 ? clip : nullptr);
    if (prior == Roam::Forward && firstTurnBack < 0) meter.sample(w,before);
    // At the first reverse decision, after the original 200 ms coast,
    // isolate the effect of withholding all subsequent motor power.
    // Continue physical integration through 12 s, including unpowered travel.
    if (prior == Roam::Rest && r.phase == Roam::Back && cause == Roam::stood &&
        reverseDecision < 0 && !r.tight && w.d.frontStatus == 0 && w.d.front.mm >= 1500 &&
        w.d.front.fresh(w.t-3) && r.looks(w.t-3) && w.t-3-r.thenAt < Roam::eyeFresh &&
        r.eye[1] >= 1500 && r.eyeThen[1] >= 1500 && w.d.ok && !w.d.hit && !w.d.lean && !w.d.tilt) {
      assert(!w.g.moving);
      reverseDecision = i;
      releaseV = w.car.v;
      decisionX = w.car.x;
      rollingAfterDecision = true;
      if (trial == 2) { heldAt = i; w.g.stop(w.t-3,"observe"); }
      if (p.test == "appear") {
        // Same new obstacle immediately after the decision, visible next sample.
        w.fixedFront = 0;
        float x = w.car.x+p.wall;
        w.car.walls.push_back({x,-5000,x,5000});
      }
    }
    if (rollingAfterDecision) {
      travelBeforeStop = std::max(0.f,w.car.x-decisionX);
      firstImpact = w.car.hardest;
      if (w.car.v <= 0) rollingAfterDecision = false;
    }
    if (heldAt >= 0) assert(!w.g.moving);
    const int way = bits[w.g.moving] & 3;
    if (prior == Roam::Forward && r.phase == Roam::Rest && firstTurnBack < 0) {
      firstTurnBack = i; cause = r.leg().why; lastRef = int(refAt-base);
    }
    if (firstTurnBack < 0 && r.phase == Roam::Forward) {
      if (r.thing()) maxRear = std::max(maxRear,r.echo[7]-r.echo[0]);
      if (r.meterMm >= 0) maxMeterAge = std::max(maxMeterAge,int(w.t-3-r.meterAt));
      if (way == 1 && first >= 0 && !trace.empty() && trace.back() == 0) {
        resume = i; startV = before;
      }
    }
    if (resume >= 0 && way != 1) {
      ++repush;
      if (startV <= 50 && startV >= 0 && i-resume < p.dead && before <= startV) ++empty;
      resume = -1;
    }
    trace.push_back(way);
    const bool stale = w.t-3-w.d.front.at >= 220 || w.t-3-w.d.rear.at >= 220 || w.d.rearStatus < 0;
    if (way && stale) staleOn += 3;
    if (p.test == "floorTilt" && i >= 1302) assert(!way);
    if (i >= 900 && trigger < 0 &&
        (stale || (p.test == "near" && w.d.front.mm > 0 && w.d.front.mm < 100) ||
         p.test == "stop" || p.test == "touch" || p.test == "tilt" || p.test == "fallen" || p.test == "imu"))
      trigger = i;
    if (trigger >= 0 && cut < 0 && !way) cut = i;
    if (w.g.mode != ROAM && heldAt < 0) { end = i; break; }
    if (i + 3 == 2601) { speed2601 = w.car.v; x2601 = w.car.x; }
    if (way == 1) {
      on += 3;
      if (trial && size_t(i/3) < original.size() && original[i/3] != 1) extra += 3;
      if (first < 0) first = i;
      if (off >= 0 && back < 0 && again < 0) {
        again = i; est = 1000*w.g.roam.v; actual = before;
      }
    } else {
      if (first >= 0 && off < 0) off = i;
      if (again >= 0 && secondEnd < 0) { secondEnd = i; after = before; }
      if (way == 2) { if (back < 0) back = i; reverse += 3; }
    }
    if (first >= 0) {
      window += 3;
      if (w.car.v == 0) { still += 3; streak += 3; } else streak = 0;
      longest = std::max(longest,streak);
      if (fabsf(w.car.v) < 60) low += 3;
    }
    peak = std::max(peak,w.car.v);
  }
  assert(staleOn == 0 && (trigger < 0 || cut == trigger));
  if (p.test == "stop" || p.test == "touch") assert(end == 900 && S(w.g.roamWhy) == p.test);
  if (p.test == "fallen") assert(end == 900 && S(w.g.roamWhy) == "tilt");
  if (p.test == "imu") assert(end == 900 && S(w.g.roamWhy) == "imu_stale");
  if (p.test == "link") assert(S(w.g.roamWhy) == "link_timeout" && w.t-3-w.g.roamSeen == 3000);
  if (p.test == "stuck") assert(S(w.g.roamWhy) == "stuck" && w.on < 40000);
  if (p.test == "frontLost" || p.test == "rearLost" || p.test == "rearError")
    assert(trigger >= 900 && end-trigger <= 1500 && S(w.g.roamWhy) == "range_lost");
  if (p.test == "near" || p.test == "tilt") assert(trigger >= 900 && cut == trigger);
  if (p.test == "back") assert(back >= 0 && w.car.hardestBack == 0);
  printf("%d,%s,%d,%d,%.1f,%d,%d,%.2f,%d,%d,%d,%d,%d,%.1f,%.1f,%.1f,%d,%d,%d,%d,%d,%d,%d,%d,%.1f,%.1f,%.1f,%.1f,%.1f,%d,%d,%d,%d,%.1f,%.1f,%d,%s,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%.1f,%.1f,%.1f,%d,%.1f,%d,%.1f,%.1f\n",
         pair,p.test.c_str(),trial,p.gain,p.drag,p.dead,p.wall,p.shake,p.eyes,
         first,off<0?-1:off-first,again,secondEnd<0?-1:secondEnd-again,est,actual,after,
         back,on,reverse,window,low,still,longest,extra,peak,w.car.x,w.car.driven,speed2601,x2601,
         trigger,cut,staleOn,w.knocks,w.car.hardest,w.car.hardestBack,end,w.g.roamWhy,firstTurnBack,cause,lastRef,maxRear,maxMeterAge,repush,empty,
         meter.windows,meter.closing,meter.below,meter.mean(meter.measured),meter.mean(meter.truth),
         meter.mean(meter.gate),reverseDecision,releaseV,heldAt,travelBeforeStop,firstImpact);
  return trace;
}

int main() {
  ambiguity();
  rearAmbiguity();
  puts("pair,case,trial,gain,drag,dead_ms,wall_mm,shake_g,eyes,first_ms,push_ms,again_ms,repush_ms,est_mm_s,actual_mm_s,after_mm_s,back_ms,fwd_on_ms,back_on_ms,window_ms,low_ms,still_ms,max_still_ms,new_fwd_ms,peak_mm_s,net_x_mm,path_mm,v2601_mm_s,x2601_mm,trigger_ms,cut_ms,stale_on_ms,knocks,front_impact_mm_s,back_impact_mm_s,end_ms,reason,forward_end_ms,why,ref_ms,max_rear_delta_mm,max_meter_age_ms,repushes,empty_repushes,far_windows,closing_windows,below_true,mean_measured,mean_actual,mean_gate,reverse_decision_ms,decision_v_mm_s,held_ms,travel_before_stop_mm,first_hit");
  int n = 0;
  auto pair = [&](const Input& p) {
    auto ref = run(++n,p,0,{});
    run(n,p,1,ref);
    run(n,p,2,ref);
  };
  for (float g : {-1.f,.04f,.11f,.20f}) pair({"reference",700,1.7f,400,0,g,true});
  for (int gain : {700,1000,1500}) for (float drag : {.6f,1.7f}) for (int dead : {200,400,600})
    for (int wall : {0,1800}) for (float g : {-1.f,.04f,.11f,.20f})
      pair({"grid",gain,drag,dead,wall,g});
  pair({"jam",700,1.7f,400,0,.11f});
  for (int front : {800,1300,2000}) pair({"lateWall",1500,.6f,200,front});
  for (auto test : {"farFixed","farJam","closing","drift6","drift10","rearWall","rearLeaves","floorEcho","floorTilt"})
    pair({test,700,1.7f,400,0,.20f,true});
  for (int gain : {700,1500}) for (float drag : {.6f,1.7f}) for (int dead : {200,400,600})
    for (float g : {-1.f,.11f,.20f}) pair({"closing",gain,drag,dead,0,g,true});
  for (int gain : {700,1500}) for (float drag : {.6f,1.7f}) for (int dead : {200,400,600})
    for (float g : {-1.f,.11f,.20f}) pair({"farFixed",gain,drag,dead,0,g,true});
  for (int gap : {150,250,350,450,550,650,750}) pair({"appear",1500,.6f,200,gap,.20f,true});
  for (auto test : {"stop","touch","imu","fallen","tilt","near","frontLost","rearLost","rearError",
                    "shortGap","link","stuck","back"}) pair({test});
}
