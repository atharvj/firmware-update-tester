if test -z "${BOOT_ORDER}"; then
    setenv BOOT_ORDER 'A B'
    setenv BOOT_A_LEFT 3
    setenv BOOT_B_LEFT 0
fi

for slot in ${BOOT_ORDER}; do
    setenv partition
    setenv attempts 0
    if test "${slot}" = A; then
        setenv partition 2
        setenv attempts "${BOOT_A_LEFT}"
    elif test "${slot}" = B; then
        setenv partition 3
        setenv attempts "${BOOT_B_LEFT}"
    fi

    if test -n "${partition}" && test -n "${attempts}" && test "${attempts}" -gt 0; then
        if part uuid virtio 0:${partition} slot_uuid && load virtio 0:${partition} ${kernel_addr_r} /boot/Image; then
            setexpr attempts ${attempts} - 1
            setenv BOOT_${slot}_LEFT "${attempts}"
            if saveenv; then
                echo "FUT boot slot=${slot} partuuid=${slot_uuid} attempts=${attempts} probe=${fut_env_probe}"
                setenv bootargs "console=ttyAMA0,115200 root=PARTUUID=${slot_uuid} rootwait rw rauc.slot=${slot}"
                booti ${kernel_addr_r} - ${fdtcontroladdr}
            else
                echo "Firmware test: U-Boot environment save failed"
                exit 1
            fi
        fi
    else
        echo "FUT skip slot=${slot} attempts=${attempts}"
    fi
done

echo "Firmware test: no bootable slot"
exit 1
