#pragma once
#include <esp_wn_iface.h>
#include <wake_model.inc>                          // made by build_rgb.py from the pinned files of esp-sr

// Hears "Jarvis" on the car itself, with or without "Hey": Espressif's ready-made WakeNet9 model
// wn9_jarvis_tts (esp-sr v1.7.1, for Espressif chips only). No sound leaves the car for this.
// esp-sr itself reads models only from a partition of their own, which a Wi-Fi update cannot write. So the
// files lie in the program, and the three functions with which its library asks for them are answered here:
// model and program always fit together, also after an update was taken back.
// Never call its clean(): for this model it follows three pointers that were never allocated (create() makes 6,
// clean() walks 9). So the model simply keeps listening while a conversation runs, and the name is long gone after it.
extern "C" {
struct srmodel_data_t { int num; char** files; char** data; int* sizes; };      // as in model_path.h of v1.7.1
struct srmodel_list_t { char** model_name; char** model_info; void* partition; void* mmap_handle; int num; srmodel_data_t** model_data; };
extern const esp_wn_iface_t esp_sr_wakenet9_quantized;
srmodel_list_t* get_static_srmodels(void) {
  static char index[] = "wn9_index", data[] = "wn9_data", info[] = "_MODEL_INFO_", name[] = "wn9_jarvis_tts";
  static char* files[] = {index, data, info};
  static char* bytes[] = {(char*)wakeIndex, (char*)wakeData, (char*)wakeInfo};
  static int sizes[] = {int(wakeIndexSize), int(wakeDataSize), int(wakeInfoSize)};
  static srmodel_data_t model = {3, files, bytes, sizes};
  static srmodel_data_t* models[] = {&model};
  static char* names[] = {name};
  static srmodel_list_t list = {};
  list.model_name = names;
  list.model_data = models;
  list.num = 1;
  return &list;
}
char* get_model_base_path(void) { return nullptr; }          // not from a file system
void* srmodel_get_model_coeff(char*) { return nullptr; }     // ESP32 only
}

namespace voice {
// The model's own limit, 0.627, is meant for "Jarvis" alone and misses every other "Hey Jarvis". Chosen with
// synthetic voices, see docs/Wake-On-S3.md; the car's own microphone has the last word. 0.5 is the least it takes.
constexpr float nameLimit = .52f;
class Name {
  model_iface_data_t* model = nullptr;
  int16_t* chunk = nullptr;
  int size = 0, have = 0;
 public:
  bool start() {
    if (model) return true;
    const auto& net = esp_sr_wakenet9_quantized;
    model = net.create("wn9_jarvis_tts", DET_MODE_90);
    if (!model) return false;
    size = net.get_samp_chunksize(model);
    if (net.get_samp_rate(model) == int(rate) && size > 0 && size <= 2048)
      chunk = static_cast<int16_t*>(heap_caps_aligned_alloc(16, size * 2, MALLOC_CAP_SPIRAM));
    if (chunk && net.set_det_threshold(model, nameLimit, 1)) return true;
    heap_caps_free(chunk);
    chunk = nullptr;
    net.destroy(model);
    model = nullptr;
    return false;
  }
  bool hear(const int16_t* s, size_t n) {
    bool found = false;
    while (n) {
      const size_t take = n < size_t(size - have) ? n : size_t(size - have);
      memcpy(chunk + have, s, take * 2);
      s += take;
      n -= take;
      have += int(take);
      if (have < size) break;
      have = 0;
      found = esp_sr_wakenet9_quantized.detect(model, chunk) == WAKENET_DETECTED || found;
    }
    return found;
  }
};
}
