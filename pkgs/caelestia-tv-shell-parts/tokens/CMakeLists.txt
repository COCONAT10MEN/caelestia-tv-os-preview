cmake_minimum_required(VERSION 3.21)
project(caelestia-tv-tokens LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_AUTOMOC ON)
find_package(Qt6 6.5 REQUIRED COMPONENTS Qml)
qt_standard_project_setup(REQUIRES 6.5)
qt_add_qml_module(tvtokens
    URI Caelestia.Config
    VERSION 1.0
    PLUGIN_TARGET tvtokens
    OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/qml/Caelestia/Config
    SOURCES tokens.h
)
target_link_libraries(tvtokens PRIVATE Qt6::Qml)
