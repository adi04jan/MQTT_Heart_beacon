# ESP-IDF component. Host builds compile these sources directly (fw/test/host/CMakeLists.txt).
idf_component_register(SRCS "hb_msg.c" "hb_frame.c" "hb_button.c" "hb_fx.c" "hb_batt.c" "hb_policy.c" "hb_core.c"
                            "hb_config.c" "hb_link.c" "hb_wire.c"
                       INCLUDE_DIRS "."
                       REQUIRES json mbedtls)
if(CONFIG_HB_BENCH_FAST_CHECKIN)  # bench only: a SLEEP checks in every 2 min, so the hourly logic shows in minutes
    target_compile_definitions(${COMPONENT_LIB} PUBLIC HB_CHECKIN_S=120 HB_CHECKIN_SLACK_S=30)
endif()
