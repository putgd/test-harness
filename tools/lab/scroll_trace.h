// Opt-in recorder for disposable copies built by scroll_compare.py. One process per replay.
#pragma once

#include "record/ScrollSession.h"
#include <QCryptographicHash>
#include <bit>
#include <fstream>

namespace replay {
using namespace putgd::scroll;
using namespace putgd::record;

// Tabs separate named fields. Keep strings lossless and on one line. No struct padding,
// clocks from the host, addresses or filenames enter the trace.
struct Trace {
    std::ofstream out;
    QCryptographicHash writes{QCryptographicHash::Sha256};
    long long count = 0;

    Trace() {
        out.exceptions(std::ios::failbit | std::ios::badbit);
        out.open("events", std::ios::binary);
    }
    ~Trace() {
        out << "complete\twrites=" << count << "\tdigest=" << writes.result().toHex().constData() << '\n';
        out.close();
    }

    void span(long long row, int left, int right, const uint8_t* pixels) {
        const long long location[] = {row, left, right};
        writes.addData(QByteArrayView(reinterpret_cast<const char*>(location), sizeof location));
        writes.addData(QByteArrayView(reinterpret_cast<const char*>(pixels), (right - left) * 4));
        ++count;
    }

    void field(const char* key, const auto& value) {
        out << '\t' << key << '=';
        using T = std::remove_cvref_t<decltype(value)>;
        if constexpr (std::is_enum_v<T>) out << int(value) << '/' << toString(value);
        else if constexpr (std::is_same_v<T, std::string>) out << QByteArray::fromStdString(value).toHex().constData();
        else if constexpr (std::is_same_v<T, double>) out << std::bit_cast<uint64_t>(value);
        else out << value;
    }

#define FIELD(k) field(#k, v.k)
    void frame(const char* kind, const TrackResult& v, const TrackTotals& totals) {
        out << kind;
        FIELD(status); FIELD(reason); FIELD(offset); FIELD(position); FIELD(addedTop); FIELD(addedBottom);
        FIELD(confidence); FIELD(byExpectation); FIELD(onHint); FIELD(recovered); FIELD(joinedVideo);
        FIELD(hintsKept); FIELD(expected); FIELD(hinted); FIELD(texturedRows); FIELD(state);
        out << '\n';
        counts(totals);
    }

    void counts(const TrackTotals& v) {
        out << "totals";
        FIELD(frames); FIELD(placed); FIELD(noMovement); FIELD(skipped); FIELD(invalid); FIELD(longestSkipRun);
        FIELD(recovered); FIELD(byExpectation); FIELD(onHint); FIELD(pinnedRegions); FIELD(capReached);
        FIELD(top); FIELD(bottom); FIELD(hiddenCells); FIELD(hiddenRows); FIELD(mismatched); FIELD(orderUnsure);
        FIELD(filledCells);
        out << '\n';
    }

    void finish(const TrackTotals& v, const TrackerCanvas& canvas, int width) {
        counts(v);
        out << "image";
        field("width", width); field("top", canvas.top()); field("bottom", canvas.bottom());
        out << '\n';
        std::vector<uint8_t> row(size_t(width) * 4);
        for (auto y = canvas.top(); y < canvas.bottom(); ++y) {
            if (!canvas.readRow(y, row.data())) throw std::runtime_error("missing canvas row");
            out.write(reinterpret_cast<const char*>(row.data()), row.size());
        }
    }

    void progress(const SessionProgress& v) {
        out << "progress";
        FIELD(state); FIELD(driver); FIELD(pausedBy); FIELD(lostToVideo); FIELD(height); FIELD(placed);
        FIELD(skipped); FIELD(steps); FIELD(pixelsPerNotch); FIELD(picture); FIELD(serial);
        out << '\n';
    }

    void session(SessionEnd end, const SessionStats& v, HandBack paused) {
        out << "session";
        field("end", end); field("pausedBy", paused);
        FIELD(frames); FIELD(placed); FIELD(noMovement); FIELD(skipped); FIELD(recovered); FIELD(longestSkipRun);
        FIELD(byExpectation); FIELD(onHint); FIELD(pinnedRegions); FIELD(hiddenCells); FIELD(hiddenRows);
        FIELD(mismatched); FIELD(orderUnsure); FIELD(filledCells); FIELD(movedByUser); FIELD(movedByPutgd);
        FIELD(framesSeen); FIELD(readMs); FIELD(steps); FIELD(notches); FIELD(autoRuns); FIELD(handBacks);
        FIELD(stepsBack); FIELD(rowsAtDone); FIELD(pxPerNotch); FIELD(maxResponseMs); FIELD(reachedEnd);
        FIELD(endBlank); FIELD(foundAgain); FIELD(endedLost); FIELD(lostToVideo); FIELD(capReached);
        FIELD(topAsked); FIELD(topReached); FIELD(toTopGaveUp); FIELD(toTopSteps); FIELD(toTopMs);
        FIELD(elapsedMs); FIELD(top); FIELD(bottom); FIELD(lastError);
        out << '\n';
    }
#undef FIELD
};
inline Trace trace;
}  // namespace replay
