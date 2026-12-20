# Writes a text file into a C++ header as one string constant:
#   cmake -DIN=<file> -DOUT=<header> -DNAME=<identifier> -P mx_embed_text.cmake
#
# The text goes in as raw string literals of at most 8000 bytes each, under MSVC's
# 16380-byte limit on a single literal; adjacent literals concatenate. The input must
# be ASCII, so a chunk boundary never splits a character.
file(READ "${IN}" text)
string(REGEX MATCH "[^\t\n\r -~]" foreign "${text}")
if(foreign)
    message(FATAL_ERROR "${IN} must be ASCII to embed")
endif()
string(FIND "${text}" ")mxtext\"" clash)
if(NOT clash EQUAL -1)
    message(FATAL_ERROR "${IN} contains the raw string delimiter )mxtext\"")
endif()
string(LENGTH "${text}" length)
set(body "")
set(start 0)
while(start LESS length)
    string(SUBSTRING "${text}" ${start} 8000 chunk)
    string(APPEND body "    R\"mxtext(${chunk})mxtext\"\n")
    math(EXPR start "${start} + 8000")
endwhile()
set(header "// Generated from ${IN} by mx_embed_text.cmake; edit that file.\n#pragma once\nstatic const char ${NAME}[] =\n${body};\n")
if(EXISTS "${OUT}")
    file(READ "${OUT}" previous)
    if(previous STREQUAL header)
        return()
    endif()
endif()
file(WRITE "${OUT}" "${header}")
