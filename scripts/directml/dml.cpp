// Testing only. A small model through the DirectML.dll we ship, on Windows' software adapter (WARP).
//   plain.exe <seconds> [connect]     the same Direct3D device without DirectML; "connect" looks a name up and opens a connection
//   model.exe <seconds> <model.onnx>  the model, on DirectML alone
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <d3d12.h>
#include <dxgi1_6.h>
#include <wrl/client.h>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>
#ifdef MODEL
#include <DirectML.h>
#include <onnxruntime_cxx_api.h>
#include <dml_provider_factory.h>
#endif
using Microsoft::WRL::ComPtr;
static void check(HRESULT hr, const char* what) { if (FAILED(hr)) { printf("FAILED %s 0x%08lx\n", what, hr); fflush(stdout); exit(1); } }

int wmain(int argc, wchar_t** argv) {
    int seconds = _wtoi(argv[1]);
    ComPtr<IDXGIFactory4> factory; check(CreateDXGIFactory1(IID_PPV_ARGS(&factory)), "factory");
    ComPtr<IDXGIAdapter> warp; check(factory->EnumWarpAdapter(IID_PPV_ARGS(&warp)), "warp");
    DXGI_ADAPTER_DESC about; warp->GetDesc(&about); printf("adapter: %ls\n", about.Description);
    ComPtr<ID3D12Device> device; check(D3D12CreateDevice(warp.Get(), D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)), "device");
    D3D12_COMMAND_QUEUE_DESC desc = {}; ComPtr<ID3D12CommandQueue> queue; check(device->CreateCommandQueue(&desc, IID_PPV_ARGS(&queue)), "queue");
    ULONGLONG end = GetTickCount64() + seconds * 1000ull;
#ifdef MODEL
    ComPtr<IDMLDevice> dml; check(DMLCreateDevice(device.Get(), DML_CREATE_DEVICE_FLAG_NONE, IID_PPV_ARGS(&dml)), "DirectML device");
    wchar_t path[MAX_PATH]; GetModuleFileNameW(GetModuleHandleW(L"DirectML.dll"), path, MAX_PATH); printf("DirectML: %ls\n", path);
    try {
        Ort::Env env(ORT_LOGGING_LEVEL_WARNING, "directml");
        Ort::SessionOptions options; options.DisableMemPattern(); options.SetExecutionMode(ORT_SEQUENTIAL);
        options.AddConfigEntry("session.disable_cpu_ep_fallback", "1");  // stops rather than use the processor
        const OrtDmlApi* api = nullptr;
        Ort::ThrowOnError(Ort::GetApi().GetExecutionProviderApi("DML", ORT_API_VERSION, reinterpret_cast<const void**>(&api)));
        Ort::ThrowOnError(api->SessionOptionsAppendExecutionProvider_DML1(options, dml.Get(), queue.Get()));
        Ort::Session session(env, argv[2], options);
        std::vector<float> in(3 * 64 * 64, 0.5f); std::vector<int64_t> shape = {1, 3, 64, 64};
        auto memory = Ort::MemoryInfo::CreateCpu(OrtArenaAllocator, OrtMemTypeDefault);
        const char* names[] = {"x"}; const char* outs[] = {"y"}; int runs = 0; float first = 0;
        while (GetTickCount64() < end) {
            auto x = Ort::Value::CreateTensor<float>(memory, in.data(), in.size(), shape.data(), shape.size());
            auto y = session.Run(Ort::RunOptions{nullptr}, names, &x, 1, outs, 1);
            first = y[0].GetTensorData<float>()[0];
            if (++runs == 1) { printf("first run done\n"); fflush(stdout); }
            Sleep(200);
        }
        printf("runs on DirectML: %d, first value %f\n", runs, first);
    } catch (const Ort::Exception& e) { printf("FAILED onnxruntime: %s\n", e.what()); return 1; }
#else
    if (argc > 2) {
        WSADATA data; WSAStartup(MAKEWORD(2, 2), &data); addrinfo hints = {}, *found = nullptr; hints.ai_family = AF_INET; hints.ai_socktype = SOCK_STREAM;
        Sleep(8000);
        int error = getaddrinfo("github.com", "443", &hints, &found);
        SOCKET s = error ? INVALID_SOCKET : socket(AF_INET, SOCK_STREAM, 0);
        printf("control connection: lookup %d, connect %d\n", error, error ? -1 : connect(s, found->ai_addr, (int)found->ai_addrlen));
    }
    while (GetTickCount64() < end) Sleep(200);
#endif
    fflush(stdout); return 0;
}
