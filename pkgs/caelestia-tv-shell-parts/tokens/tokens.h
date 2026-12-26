#pragma once

// Caelestia TV OS: the part of Caelestia's "Tokens" that its logo and motion components
// read (how long things move and along which curve), without the rest of the desktop shell.

#include <QEasingCurve>
#include <QObject>
#include <QPointF>
#include <QtQml/qqmlregistration.h>

#include <initializer_list>

class TvDurations : public QObject {
    Q_OBJECT
    QML_ANONYMOUS
    Q_PROPERTY(int small MEMBER m_small CONSTANT)
    Q_PROPERTY(int normal MEMBER m_normal CONSTANT)
    Q_PROPERTY(int large MEMBER m_large CONSTANT)
    Q_PROPERTY(int extraLarge MEMBER m_extraLarge CONSTANT)
    Q_PROPERTY(int expressiveFastSpatial MEMBER m_fastSpatial CONSTANT)
    Q_PROPERTY(int expressiveDefaultSpatial MEMBER m_defaultSpatial CONSTANT)
    Q_PROPERTY(int expressiveSlowSpatial MEMBER m_slowSpatial CONSTANT)
    Q_PROPERTY(int expressiveFastEffects MEMBER m_fastEffects CONSTANT)
    Q_PROPERTY(int expressiveDefaultEffects MEMBER m_defaultEffects CONSTANT)
    Q_PROPERTY(int expressiveSlowEffects MEMBER m_slowEffects CONSTANT)

public:
    using QObject::QObject;

private:
    int m_small = 200, m_normal = 400, m_large = 600, m_extraLarge = 1000;
    int m_fastSpatial = 350, m_defaultSpatial = 500, m_slowSpatial = 650;
    int m_fastEffects = 150, m_defaultEffects = 200, m_slowEffects = 300;
};

class TvAnim : public QObject {
    Q_OBJECT
    QML_ANONYMOUS
    Q_PROPERTY(bool enabled MEMBER m_enabled CONSTANT)
    Q_PROPERTY(TvDurations* durations MEMBER m_durations CONSTANT)
    Q_PROPERTY(QEasingCurve standard MEMBER m_standard CONSTANT)
    Q_PROPERTY(QEasingCurve emphasized MEMBER m_emphasized CONSTANT)
    Q_PROPERTY(QEasingCurve expressiveFastSpatial MEMBER m_fastSpatial CONSTANT)
    Q_PROPERTY(QEasingCurve expressiveDefaultSpatial MEMBER m_defaultSpatial CONSTANT)
    Q_PROPERTY(QEasingCurve expressiveSlowSpatial MEMBER m_slowSpatial CONSTANT)
    Q_PROPERTY(QEasingCurve expressiveFastEffects MEMBER m_fastEffects CONSTANT)
    Q_PROPERTY(QEasingCurve expressiveDefaultEffects MEMBER m_defaultEffects CONSTANT)
    Q_PROPERTY(QEasingCurve expressiveSlowEffects MEMBER m_slowEffects CONSTANT)

public:
    explicit TvAnim(QObject* parent = nullptr)
        : QObject(parent), m_durations(new TvDurations(this)) {}

private:
    // Points come in threes: two handles and an end.
    static QEasingCurve curve(std::initializer_list<QPointF> points) {
        QEasingCurve c(QEasingCurve::BezierSpline);
        for (auto p = points.begin(); p + 2 < points.end(); p += 3)
            c.addCubicBezierSegment(p[0], p[1], p[2]);
        return c;
    }

    bool m_enabled = true;
    TvDurations* m_durations;
    QEasingCurve m_standard = curve({{0.2, 0}, {0, 1}, {1, 1}});
    QEasingCurve m_emphasized = curve({{0.05, 0}, {2.0 / 15, 0.06}, {1.0 / 6, 0.4},
                                       {5.0 / 24, 0.82}, {0.25, 1}, {1, 1}});
    QEasingCurve m_fastSpatial = curve({{0.42, 1.67}, {0.21, 0.9}, {1, 1}});
    QEasingCurve m_defaultSpatial = curve({{0.38, 1.21}, {0.22, 1}, {1, 1}});
    QEasingCurve m_slowSpatial = curve({{0.39, 1.29}, {0.35, 0.98}, {1, 1}});
    QEasingCurve m_fastEffects = curve({{0.31, 0.94}, {0.34, 1}, {1, 1}});
    QEasingCurve m_defaultEffects = curve({{0.34, 0.8}, {0.34, 1}, {1, 1}});
    QEasingCurve m_slowEffects = curve({{0.34, 0.88}, {0.34, 1}, {1, 1}});
};

class Tokens : public QObject {
    Q_OBJECT
    QML_ELEMENT
    QML_SINGLETON
    Q_PROPERTY(TvAnim* anim MEMBER m_anim CONSTANT)

public:
    explicit Tokens(QObject* parent = nullptr) : QObject(parent), m_anim(new TvAnim(this)) {}

private:
    TvAnim* m_anim;
};
