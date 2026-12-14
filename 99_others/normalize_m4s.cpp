/*
Usage:
  normalize_m4s.exe [video-root]

Scans numeric-named subfolders directly under video-root (or PATH_VIDEO when
omitted). Each folder must contain .videoInfo and at least two .m4s files.
ffmpeg.exe must be available on PATH. It removes the 9-byte Bilibili prefix
from each M4S file, muxes the available streams into a titled MP4, and
copies/renames the cover.
Existing output files are not overwritten. Progress is printed for each stage.
*/

#include <cstdio>
#include <fstream>
#include <iostream>
#include <filesystem>
#include <string>
#include <locale>
#include <codecvt>
#include <algorithm>
#include <cstdint>
#include <sstream>
#include <vector>

#include "../00_include/nlohmann/json.hpp"

using namespace std;
using json = nlohmann::json;

const string PATH_VIDEO = "D:\\Jackie\\Videos\\test";
const string PATH_VIDEO_INFO = PATH_VIDEO + "\\.videoInfo";

bool isFloatStream(const string &str)
{
    stringstream ss(str);
    float f;
    char remaining;
    // Attempt to extract a float and then check if anything else remains
    return (ss >> f && !(ss >> remaining));
}

bool trim_file_bytes(const string &input_filename, const string &output_filename, size_t bytes_to_trim, size_t file_index, size_t file_count)
{
    ifstream input_file(input_filename, ios::in | ios::binary);
    if (!input_file.is_open())
    {
        cerr << " > Err - Tri: opening input file: " << input_filename << endl;
        return false;
    }

    const uintmax_t input_size = filesystem::file_size(input_filename);
    if (input_size <= bytes_to_trim)
    {
        cerr << " > Err - Tri: input file is too small: " << input_filename << endl;
        return false;
    }

    if (!input_file.seekg(bytes_to_trim, ios::beg))
    {
        cerr << " > Err - Tri: seeking in input file. The file might be too small." << endl;
        return false;
    }

    ofstream output_file(output_filename, ios::out | ios::binary);
    if (!output_file.is_open())
    {
        cerr << " > Err - Tri: opening output file: " << output_filename << endl;
        return false;
    }

    const uintmax_t bytes_to_copy = input_size - bytes_to_trim;
    uintmax_t bytes_copied = 0;
    int last_reported_percent = 0;
    cout << " > Progress - M4s [" << file_index << "/" << file_count << "]: 0%" << endl;

    vector<char> buffer(4096); // 4KB buffer
    while (true)
    {
        input_file.read(buffer.data(), buffer.size());
        const streamsize bytes_read = input_file.gcount();
        if (bytes_read > 0)
        {
            output_file.write(buffer.data(), bytes_read);
            if (!output_file)
            {
                cerr << " > Err - Tri: writing output file: " << output_filename << endl;
                return false;
            }

            bytes_copied += static_cast<uintmax_t>(bytes_read);
            const int percent = static_cast<int>(static_cast<double>(bytes_copied) / bytes_to_copy * 100.0);
            if (percent >= last_reported_percent + 10 || percent == 100)
            {
                cout << " > Progress - M4s [" << file_index << "/" << file_count << "]: " << percent << "%" << endl;
                last_reported_percent = percent;
            }
        }
        if (!input_file)
        {
            break;
        }
    }

    output_file.close();
    if (!output_file)
    {
        cerr << " > Err - Tri: closing output file failed: " << output_filename << endl;
        return false;
    }
    return true;
}

int run_ffmpeg_with_progress(const string &cmd, double duration_seconds)
{
    FILE *pipe = _popen(cmd.c_str(), "r");
    if (pipe == nullptr)
    {
        cerr << " > Err - Mp4: failed to start ffmpeg.exe." << endl;
        return 1;
    }

    cout << " > Progress - Mp4: 0%" << endl;
    int last_reported_percent = 0;
    char buffer[256];
    while (fgets(buffer, sizeof(buffer), pipe) != nullptr)
    {
        const string line(buffer);
        const string key("out_time_ms=");
        if (duration_seconds <= 0 || line.compare(0, key.size(), key) != 0)
        {
            continue;
        }

        long long elapsed_microseconds = 0;
        istringstream value(line.substr(key.size()));
        if (!(value >> elapsed_microseconds) || elapsed_microseconds < 0)
        {
            continue;
        }

        // FFmpeg reports out_time_ms in microseconds despite the field name.
        const int percent = min(99, static_cast<int>(elapsed_microseconds / (duration_seconds * 1000000.0) * 100.0));
        if (percent > last_reported_percent)
        {
            cout << " > Progress - Mp4: " << percent << "%" << endl;
            last_reported_percent = percent;
        }
    }

    const int ret = _pclose(pipe);
    if (ret != 0)
    {
        cerr << " > Err - Mp4: ffmpeg.exe failed with exit code " << ret << "." << endl;
        return ret;
    }

    if (last_reported_percent < 100)
    {
        cout << " > Progress - Mp4: 100%" << endl;
    }
    return 0;
}

int norm_path(const string &path)
{
    string path_info(path + "\\.videoInfo");
    ifstream file_info(path_info);
    if (!file_info.is_open())
    {
        cerr << " > Err - Inf: opening file failed." << endl;
        file_info.close();
        return 1;
    }
    if (!json::accept(file_info))
    {
        cerr << " > Err - Inf: not a valid json file." << endl;
        file_info.close();
        return 1;
    }
    file_info.seekg(0);
    json jf = json::parse(file_info);
    if (!jf.is_object())
    {
        cerr << " > Err - Inf: not a json object." << endl;
        file_info.close();
        return 1;
    }
    if (!jf.contains("title"))
    {
        cerr << " > Err - Inf: key 'title' doesn't exist." << endl;
        file_info.close();
        return 1;
    }
    string title(jf["title"]);
    if (!jf.contains("groupTitle"))
    {
        cerr << " > Err - Inf: key 'groupTitle' doesn't exist." << endl;
        file_info.close();
        return 1;
    }
    string group_title(jf["groupTitle"]);
    string filename_txt(path + "\\" + group_title + "-" + title + ".txt");
    if (filesystem::exists(filename_txt))
    {
        cerr << " > Err - Txt: file already exists." << endl;
        file_info.close();
        return 1;
    }

    vector<string> input_files;
    for (const auto &entry : filesystem::directory_iterator(path))
    {
        const auto &p(entry.path());
        if (!filesystem::is_regular_file(p))
        {
            continue;
        }
        const auto &ext(p.extension().string());
        if (ext != ".m4s")
        {
            continue;
        }
        const string &input_filename(p.string());
        input_files.push_back(input_filename);
    }
    if (input_files.size() < 2)
    {
        cerr << " > Err - M4s: need at least two m4s files." << endl;
        return 1;
    }
    sort(input_files.begin(), input_files.end(), [](const string &left, const string &right)
    {
        return filesystem::file_size(left) > filesystem::file_size(right);
    });

    vector<string> output_files;
    int index(0);
    for (size_t i = 0; i < input_files.size(); ++i)
    {
        const auto &filename = input_files[i];
        const string &filename_m4s(path + "\\" + to_string(index) + ".m4s");
        if (filesystem::exists(filename_m4s))
        {
            cerr << " > Err - M4s: file already exists." << endl;
            return 1;
        }
        output_files.push_back(filename_m4s);
        cout << " > Log - M4s [" << (i + 1) << "/" << input_files.size() << "]: " << filename_m4s << endl;
        if (!trim_file_bytes(filename, filename_m4s, 9, i + 1, input_files.size()))
        {
            return 1;
        }
        ++index;
    }

    string filename_mp4(path + "\\" + title + ".mp4");
    if (filesystem::exists(filename_mp4))
    {
        cerr << " > Err - Mp4: file already exists." << endl;
        return 1;
    }
    cout << " > Log - Mp4: " << filename_mp4 << endl;
    string cmd("ffmpeg.exe -hide_banner -loglevel error -progress pipe:1 -nostats");
    for (const auto &filename : output_files)
    {
        cmd += " -i \"" + filename + "\"";
    }
    // Let FFmpeg choose the best video and audio across available representations.
    cmd += " -codec copy \"" + filename_mp4 + "\"";
    // cout << " > Log - CMD: " << cmd << endl;
    const double duration_seconds = jf.contains("duration") && jf["duration"].is_number()
        ? jf["duration"].get<double>()
        : 0.0;
    int ret(run_ffmpeg_with_progress(cmd, duration_seconds));
    if (ret != 0)
    {
        return ret;
    }

    // Attempt to remove the file
    for (const auto &filename : output_files)
    {
        if (remove(filename.c_str()) != 0)
        {
            cerr << " > Err - M4s: deleting file failed." << endl;
            return 1;
        }
    }

    cout << " > Log - Txt: " << filename_txt << endl;
    ofstream file_txt(filename_txt, ios::out | ios::binary);
    if (!file_txt.is_open())
    {
        cerr << " > Err - Txt: creating file failed." << endl;
        return 1;
    }
    file_txt.close();

    string filename_jpg(path + "\\image.jpg");
    string filename_png(path + "\\image.png");
    if (filesystem::exists(filename_jpg))
    {
        cout << " > Log - Jpg: " << filename_jpg << endl;
        string filename(path + "\\" + title + ".jpg");
        if (filesystem::exists(filename))
        {
            cerr << " > Err - Jpg: file already exists." << endl;
            return 1;
        }
        filesystem::copy_file(filename_jpg, filename);
    }
    else if (filesystem::exists(filename_png))
    {
        cout << " > Log - Png: " << filename_png << endl;
        string filename(path + "\\" + title + ".png");
        if (filesystem::exists(filename))
        {
            cerr << " > Err - Png: file already exists." << endl;
            return 1;
        }
        filesystem::rename(filename_png, filename);
    }

    cout << " > Progress - Dir: 100%" << endl;
    return 0;
}

int main(int argc, char *argv[])
{
    setlocale(LC_ALL, ".UTF-8");

    string path(PATH_VIDEO);
    if (argc > 1)
    {
        path = argv[1];
    }
    else
    {
        cout << " > Log - Arg: please input a file path > ";
        cin >> path;
    }

    vector<filesystem::path> path_list;
    for (const auto &entry : filesystem::directory_iterator(path))
    {
        const auto &p(entry.path());
        if (!filesystem::is_directory(p))
        {
            continue;
        }
        const auto &dir_name(p.stem().string());
        if (!isFloatStream(dir_name))
        {
            continue;
        }
        path_list.push_back(p);
    }

    for (size_t i = 0; i < path_list.size(); ++i)
    {
        const auto &p = path_list[i];
        const string &path(p.string());
        cout << " > Log - Dir [" << (i + 1) << "/" << path_list.size() << "]: " << path << endl;
        int ret(norm_path(path));
        if (ret != 0)
        {
            return ret;
        }
    }

    return 0;
}